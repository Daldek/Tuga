"""The layer behind a proxy: clients, schemes and OGC API's links (AGI-6.9)."""

from __future__ import annotations

from typing import Any

import pytest
from asgi_client import CLIENTS, OLD, App, ask, layer_of

from tuga import absolute_link, caller

PROXY = "127.0.0.1"
FORWARDED = {"x_forwarded_proto": "https", "x_forwarded_prefix": "/gamma"}


def _href(layer: Any, **request: Any) -> str:
    return str(ask(layer, "/ogcapi/", **request)[2]["href"])


def test_a_forged_address_does_not_escape_the_limit() -> None:
    layer = layer_of(App(), request_limit=1)
    asked = [ask(layer, x_forwarded_for=f"198.51.100.{n}")[0] for n in (1, 2)]
    assert asked == [200, 429]


def test_a_forged_address_left_of_the_proxys_does_not_escape_it() -> None:
    layer = layer_of(App(), request_limit=1)
    hops = [f"198.51.100.{n}, 192.0.2.7" for n in (1, 2)]
    asked = [ask(layer, address=PROXY, x_forwarded_for=hop)[0] for hop in hops]
    assert asked == [200, 429]


def test_the_app_gets_the_client_and_scheme_a_trusted_proxy_names() -> None:
    app = App()
    ask(
        layer_of(app, proxy_prefix=True),
        address=PROXY,
        x_forwarded_for="198.51.100.7",
        x_forwarded_host="evil.example",
        forwarded="host=evil.example",
        **FORWARDED,
    )
    (scope,) = app.scopes
    assert scope["client"] == ("198.51.100.7", 0)
    assert scope["scheme"] == "https"
    assert caller(scope).client.name == "198.51.100.7"
    assert [name for name, _ in scope["headers"]] == [
        b"x-forwarded-proto",
        b"x-forwarded-prefix",
    ]


def test_the_app_gets_nothing_another_peer_forwards() -> None:
    app = App()
    ask(layer_of(app), x_forwarded_for="198.51.100.7", accept="x/y", **FORWARDED)
    (scope,) = app.scopes
    assert scope["client"] == ("192.0.2.1", 5)
    assert scope["scheme"] == "http"
    assert scope["headers"] == [(b"accept", b"x/y")]


def test_a_link_names_the_address_the_client_used() -> None:
    layer = layer_of(App(), proxy_prefix=True)
    asked = {"host": "gamma.example:8443", "address": PROXY}
    assert _href(layer, **asked) == "http://gamma.example:8443/ogcapi/"
    linked = _href(layer, **asked, **FORWARDED)
    assert linked == "https://gamma.example:8443/gamma/ogcapi/"


def test_a_prefix_an_ordinary_proxy_passes_on_is_not_believed() -> None:
    app = App()
    asked = {"host": "gamma.example", "address": PROXY, **FORWARDED}
    assert _href(layer_of(app), **asked) == "https://gamma.example/ogcapi/"
    assert [name for name, _ in app.scopes[0]["headers"]] == [
        b"host",
        b"x-forwarded-proto",
    ]
    # nor is another peer's where the proxy sends one
    asked["address"] = "192.0.2.1"
    linked = _href(layer_of(App(), proxy_prefix=True), **asked)
    assert linked == "http://gamma.example/ogcapi/"


def test_no_link_is_built_from_a_forwarded_host() -> None:
    evil = {
        "host": "gamma.example",
        "x_forwarded_host": "evil.example",
        "forwarded": "host=evil.example",
    }
    by_proxy = _href(layer_of(App()), address=PROXY, **evil)
    by_front = _href(layer_of(App(), clients=CLIENTS), key=OLD, **evil)
    assert by_proxy == by_front == "http://gamma.example/ogcapi/"


def test_with_a_key_file_only_a_known_key_forwards() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS)
    asked = {"host": "gamma.example", "address": "198.51.100.1", **FORWARDED}
    assert _href(layer, key=OLD, **asked) == "https://gamma.example/gamma/ogcapi/"
    # a trusted proxy's address is no key
    refused = ask(layer, "/ogcapi/", **{**asked, "address": PROXY})
    assert refused[0] == 401
    assert "gamma.example" not in str(refused)
    assert len(app.scopes) == 1


def test_with_a_key_file_no_address_is_read() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS, request_limit=1)
    asked = [
        ask(layer, key=OLD, address=PROXY, x_forwarded_for=f"198.51.100.{n}")[0]
        for n in (1, 2)
    ]
    assert asked == [200, 429]
    assert "198.51.100" not in repr(app.scopes)


@pytest.mark.parametrize(
    ("hosts", "server", "origin"),
    [
        (["[2001:db8::1]:8080"], None, "http://[2001:db8::1]:8080"),
        (["a.example", "evil.example"], ("192.0.2.5", 80), "http://192.0.2.5:80"),
        (['evil.example/"><b>'], ("::1", 8000), "http://[::1]:8000"),
        (["user@evil.example"], ("/run/gamma.sock", None), "http://localhost"),
        ([], None, "http://localhost"),
    ],
)
def test_a_host_that_names_none_is_not_repeated_to_a_front(
    hosts: list[str], server: Any, origin: str
) -> None:
    sent = [("host", value) for value in hosts]
    layer = layer_of(App(), clients=CLIENTS)
    linked = _href(layer, key=OLD, sent=sent, more={"server": server})
    assert linked == f"{origin}/ogcapi/"


def test_a_mounted_server_links_below_its_mount() -> None:
    app = App()
    more = {"root_path": "/tools/żaba"}
    asked = {"host": "h", "address": PROXY, **FORWARDED}
    layer = layer_of(app, proxy_prefix=True)
    ask(layer, "/tools/żaba/ogcapi/x", more=more, **asked)
    (scope,) = app.scopes
    # what a router of the app does to the scope does not move the link
    inner = {**scope, "root_path": "/tools/żaba/ogcapi"}
    expected = "https://h/gamma/tools/%C5%BCaba/ogcapi/"
    assert absolute_link(inner, "/ogcapi/") == expected
    with pytest.raises(ValueError, match="starts with /"):
        absolute_link(scope, "ogcapi/")
