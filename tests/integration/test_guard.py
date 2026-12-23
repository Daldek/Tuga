"""What a page of another site can make a browser send (AGI-6.9)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from asgi_client import CLIENTS, OLD, SERVICE, App, ask, layer_of

from tuga import Layer, TugaError

HOSTS = ["https://Gamma.example:8443/app/", "lan.example", "192.0.2.10:8070"]


def _reason(answer: Any) -> tuple[int, str | None]:
    return answer[0], answer[2].get("details", {}).get("reason")


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST:8070",
        "127.0.0.1:8070",
        "127.0.0.2",
        "[::1]:8070",
        "gamma.example",
        "gamma.example:1",
        "lan.example",
        "192.0.2.10",
    ],
)
def test_a_server_answers_for_its_own_names(host: str) -> None:
    assert ask(layer_of(App(), hosts=HOSTS), host=host)[0] == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:8070",
        "gamma.example.evil.example",
        "localhost.evil.example",
        "127.0.0.1.evil.example",
        "192.0.2.11",
        "0.0.0.0",
        "localhost@evil.example",
        "",
    ],
)
def test_another_name_pointed_at_the_server_is_refused(host: str) -> None:
    app = App()
    layer = layer_of(app, hosts=HOSTS, request_limit=1)
    for _ in range(2):  # and takes nothing of the person's limit
        assert _reason(ask(layer, host=host)) == (403, "invalid_host")
    assert ask(layer, host="localhost")[0] == 200
    assert len(app.scopes) == 1


def test_two_hosts_are_none_and_no_host_is_no_browser() -> None:
    layer = layer_of(App())
    twice = [("host", "localhost"), ("host", "evil.example")]
    assert _reason(ask(layer, sent=twice)) == (403, "invalid_host")
    assert ask(layer)[0] == 200


def test_health_and_a_front_have_the_names_they_have() -> None:
    assert ask(layer_of(App()), "/health", host="gamma-1:8070")[0] == 200
    front = layer_of(App(), clients=CLIENTS)
    page = {"origin": "https://kappa.example", "sec_fetch_site": "cross-site"}
    asked = {"method": "POST", "host": "kappa.example", **page}
    assert ask(front, key=OLD, **asked)[0] == 200
    assert _reason(ask(front, **asked)) == (401, "front_key_missing")


@pytest.mark.parametrize(
    ("headers", "passes"),
    [
        ({}, True),
        ({"sec_fetch_site": "same-origin"}, True),
        ({"sec_fetch_site": "none"}, True),
        ({"sec_fetch_site": "cross-site"}, False),
        ({"sec_fetch_site": "cross-site", "origin": "https://gamma.example"}, False),
        ({"sec_fetch_site": "same-site", "origin": "https://lan.example"}, True),
        ({"sec_fetch_site": "same-site", "origin": "https://b.example"}, False),
        ({"sec_fetch_site": "same-site"}, False),
        ({"origin": "http://localhost:8070"}, True),
        ({"origin": "http://[::1]:8070"}, True),
        ({"origin": "https://gamma.example:8443"}, True),
        ({"origin": "https://evil.example"}, False),
        ({"origin": "https://gamma.example.evil.example"}, False),
        ({"origin": "null"}, False),
        ({"origin": "http://[::1"}, False),
    ],
)
def test_a_page_of_another_site_writes_nothing(
    headers: dict[str, str], passes: bool
) -> None:
    app = App()
    layer = layer_of(app, hosts=HOSTS, request_limit=20)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        expected = (200, None) if passes else (403, "cross_site")
        assert _reason(ask(layer, method=method, **headers)) == expected
    assert len(app.scopes) == (4 if passes else 0)
    # a page may lead to the server; what it reads is the browser's to refuse
    assert ask(layer, **headers)[0] == 200


@pytest.mark.parametrize(
    ("headers", "closed"),
    [
        ([], False),
        ([(b"origin", b"http://localhost:8070")], False),
        ([(b"origin", b"https://evil.example")], True),
        ([(b"host", b"evil.example")], True),
    ],
)
def test_a_page_of_another_site_opens_no_websocket(headers: Any, closed: bool) -> None:
    app = App()
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {}

    scope = {"type": "websocket", "path": "/live", "headers": headers}
    asyncio.run(layer_of(app)(scope, receive, send))
    assert (sent == [{"type": "websocket.close", "code": 1008}]) is closed
    assert (app.scopes == []) is closed


@pytest.mark.parametrize(
    ("headers", "taken"),
    [
        ({}, True),
        ({"content_length": "0"}, True),
        ({"content_length": "0", "content_type": "text/plain"}, True),
        ({"content_length": "2", "content_type": "application/json"}, True),
        ({"content_length": "2", "content_type": "Application/JSON; charset=x"}, True),
        ({"content_length": "2", "content_type": "text/plain"}, False),
        ({"content_length": "2"}, False),
        ({"transfer_encoding": "chunked"}, False),
        ({"content_length": "0", "transfer_encoding": "chunked"}, False),
        ({"content_type": "application/x-www-form-urlencoded"}, False),
        ({"content_length": "2", "content_type": "multipart/form-data; b=1"}, False),
    ],
)
def test_a_post_takes_the_types_the_server_names(
    headers: dict[str, str], taken: bool
) -> None:
    expected = (200, None) if taken else (400, "content_type")
    for settings, key in (({}, None), ({"clients": CLIENTS}, OLD)):
        layer = layer_of(App(), **settings)
        assert _reason(ask(layer, method="POST", key=key, **headers)) == expected
    named = ["application/json", "Multipart/Form-Data"]
    form = {"content_length": "2", "content_type": "multipart/form-data; b=1"}
    assert ask(layer_of(App(), content_types=named), method="POST", **form)[0] == 200


@pytest.mark.parametrize("host", ["", "https://", "a b", "*", "http://[::1"])
def test_a_host_that_is_none_stops_the_start(host: str) -> None:
    with pytest.raises(TugaError) as caught:
        Layer(App(), service=SERVICE, hosts=[host])
    assert caught.value.details == {"reason": "host_invalid", "value": host}


def test_one_string_is_no_list() -> None:
    with pytest.raises(ValueError, match="hosts is a list"):
        Layer(App(), service=SERVICE, hosts="gamma.example")
    with pytest.raises(TugaError):
        Layer(App(), service=SERVICE, content_types=["json"])
