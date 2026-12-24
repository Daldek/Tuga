"""The layer around an app: keys, keyed runs and limits (AGI-6.8 to AGI-6.10, 6.13)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from asgi_client import CLIENTS, NEW, OLD, SERVICE, TOOL, App, ask, layer_of

from tuga import Layer, RateLimiter, caller


def _reason(answer: tuple[int, dict[str, str], dict[str, Any]]) -> tuple[int, str, str]:
    status, headers, body = answer
    assert headers["content-type"] == "application/problem+json"
    assert body["status"] == status
    return status, body["code"], body["details"]["reason"]


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({}, "front_key_missing"),
        ({"key": "d" * 64}, "front_key_invalid"),
        ({"key": ""}, "front_key_invalid"),
        ({"key": "zażółć".encode().decode("latin-1")}, "front_key_invalid"),
        ({"authorization": f"Basic {OLD}"}, "front_key_invalid"),
        ({"authorization": OLD}, "front_key_invalid"),
    ],
)
def test_a_request_without_a_known_key_is_refused(
    headers: dict[str, str], reason: str
) -> None:
    app = App()
    answer = ask(layer_of(app, clients=CLIENTS), **headers)
    assert _reason(answer) == (401, "unauthorized", reason)
    assert answer[1]["www-authenticate"] == "Bearer"
    assert OLD not in json.dumps(answer)
    assert app.scopes == []


def test_two_keys_in_one_request_are_no_key() -> None:
    app = App()
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"authorization", f"Bearer {k}".encode()) for k in (OLD, TOOL)],
    }
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {}

    asyncio.run(layer_of(app, clients=CLIENTS)(scope, receive, send))
    assert sent[0]["status"] == 401
    assert app.scopes == []


@pytest.mark.parametrize(
    ("key", "name"), [(OLD, "latarnik"), (NEW, "latarnik"), (TOOL, "meteorolog")]
)
def test_the_app_learns_the_client_and_never_its_key(key: str, name: str) -> None:
    app = App()
    status, _, _ = ask(layer_of(app, clients=CLIENTS), key=key, accept="x/y")
    assert status == 200
    (scope,) = app.scopes
    assert caller(scope).client.name == name
    assert scope["headers"] == [(b"accept", b"x/y")]
    assert key not in repr(scope)


@pytest.mark.parametrize("path", ["/", "/api/admin/status", "/ogcapi/", "/healthy"])
def test_no_path_is_outside_the_check(path: str) -> None:
    assert ask(layer_of(App(), clients=CLIENTS), path)[0] == 401


def test_health_needs_no_key_and_is_not_limited() -> None:
    layer = layer_of(App(), clients=CLIENTS, request_limit=1)
    assert [ask(layer, "/health")[0] for _ in range(3)] == [200] * 3
    assert ask(layer, "/health", method="HEAD")[0] == 200
    status, headers, body = ask(layer, "/health", method="POST")
    assert (status, body["code"]) == (405, "method_not_allowed")
    assert headers["allow"] == "GET, HEAD"


def _keyed(method: str, path: str) -> bool:
    return (method, path) == ("POST", "/api/v1/store/sync")


def test_a_head_of_a_keyed_route_is_the_run_its_get_is() -> None:
    app = App()
    layer = layer_of(
        app, clients=CLIENTS, is_keyed_run=lambda m, p: (m, p) == ("GET", "/x")
    )
    assert ask(layer, "/x", method="HEAD", key=OLD)[0] == 403
    assert app.scopes == []


@pytest.mark.parametrize("clients", [None, CLIENTS])
@pytest.mark.parametrize("char", ["\n", "\r", "\x00", "\x7f", "\x85"])
def test_a_control_character_opens_no_keyed_route(clients: Any, char: str) -> None:
    ran = []

    async def router(scope: Any, receive: Any, send: Any) -> None:
        # as Starlette up to 1.10 compiles a route: `$` matches before a last newline
        if re.match(r"^/api/v1/store/sync$", scope["path"]):
            ran.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    layer = Layer(router, service=SERVICE, clients=clients, is_keyed_run=_keyed)
    path = f"/api/v1/store/sync{char}"
    for key in (None, OLD):
        answer = ask(layer, path, method="POST", key=key)
        assert _reason(answer) == (404, "not_found", "unknown_route")
    assert ask(layer, f"/health{char}")[0] == 404
    assert ran == []


def test_a_websocket_with_a_control_character_is_closed() -> None:
    app = App()
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {}

    scope = {"type": "websocket", "path": "/live\n", "headers": []}
    asyncio.run(layer_of(app)(scope, receive, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert app.scopes == []


def test_a_run_the_layer_checked_is_not_refused_when_the_server_asks_again() -> None:
    app = App()
    layer = layer_of(app, run_key="secret", is_keyed_run=_keyed)
    ask(layer, "/api/v1/store/sync", method="POST", x_api_key="secret")
    (scope,) = app.scopes
    assert caller(scope).run_refused(scope) is None


def test_with_a_key_file_no_run_key_reaches_the_app() -> None:
    app = App()
    ask(layer_of(app, clients=CLIENTS), key=OLD, x_api_key="secret", accept="x/y")
    assert app.scopes[0]["headers"] == [(b"accept", b"x/y")]


def test_a_keyed_run_only_the_server_can_tell_is_refused_alike() -> None:
    app = App()
    ask(layer_of(app, clients=CLIENTS, run_key="secret"), key=OLD, x_api_key="secret")
    ask(layer_of(app, run_key="secret"), x_api_key="wrong")
    ask(layer_of(app, run_key="secret"), x_api_key="secret")
    front, wrong, right = [caller(s).run_refused(s) for s in app.scopes]
    assert front is not None
    assert wrong is not None
    assert front.body["details"] == {"reason": "public_read_only"}
    assert wrong.body["details"] == {"reason": "api_key_invalid"}
    assert right is None


def test_a_front_runs_nothing_that_needs_the_servers_key() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS, run_key="secret", is_keyed_run=_keyed)
    run = {"path": "/api/v1/store/sync", "method": "POST", "key": OLD}
    answer = ask(layer, **run, x_api_key="secret")
    assert _reason(answer) == (403, "forbidden", "public_read_only")
    assert app.scopes == []


@pytest.mark.parametrize(
    ("run_key", "sent", "reason"),
    [
        (None, {}, "api_key_not_configured"),
        (None, {"x_api_key": "None"}, "api_key_not_configured"),
        ("secret", {}, "api_key_missing"),
        ("secret", {"x_api_key": "Secret"}, "api_key_invalid"),
    ],
)
def test_without_a_front_a_keyed_run_needs_the_servers_key(
    run_key: str | None, sent: dict[str, str], reason: str
) -> None:
    layer = layer_of(App(), run_key=run_key, is_keyed_run=_keyed)
    answer = ask(layer, "/api/v1/store/sync", method="POST", **sent)
    assert _reason(answer) == (401, "unauthorized", reason)


def test_the_servers_key_runs_and_reaches_no_app() -> None:
    app = App()
    layer = layer_of(app, run_key="secret", is_keyed_run=_keyed)
    run = ask(layer, "/api/v1/store/sync", method="POST", x_api_key="secret")
    assert run[0] == 200
    assert "secret" not in repr(app.scopes)


def test_a_key_past_its_limit_waits_and_others_do_not() -> None:
    layer = layer_of(App(), clients=CLIENTS, request_limit=2)
    assert [ask(layer, key=OLD)[0] for _ in range(2)] == [200, 200]
    answer = ask(layer, key=OLD)
    assert _reason(answer) == (429, "rate_limited", "request_limit")
    assert 1 <= int(answer[1]["retry-after"]) <= 60
    assert ask(layer, key=TOOL)[0] == 200


def test_without_a_front_each_address_is_a_client() -> None:
    layer = layer_of(App(), request_limit=1)
    asked = [ask(layer, address=a)[0] for a in ("192.0.2.1", "192.0.2.1", "192.0.2.2")]
    assert asked == [200, 429, 200]


def test_without_a_front_an_ipv6_network_of_64_bits_is_a_client() -> None:
    app = App()
    layer = layer_of(app, request_limit=1)
    addresses = ["2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1"]
    assert [ask(layer, address=a)[0] for a in addresses] == [200, 429, 200]
    names = [caller(scope).client.name for scope in app.scopes]
    assert names == ["2001:db8:1:2::/64", "2001:db8:1:3::/64"]
    assert app.scopes[0]["client"][0] == "2001:db8:1:2::1"


def test_a_servers_own_limit_counts_the_layers_client() -> None:
    app = App()
    layer = layer_of(app)
    for address in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1"):
        ask(layer, address=address)
    plans = RateLimiter(1, 600)
    waits = [plans.wait(caller(scope).client) for scope in app.scopes]
    assert (waits[0], waits[2]) == (0, 0)
    assert 599 <= waits[1] <= 600


def test_a_request_the_server_leaves_out_is_not_limited() -> None:
    layer = layer_of(
        App(),
        clients=CLIENTS,
        request_limit=2,
        is_limited=lambda method, path: path.startswith("/api/v1/"),
    )
    paths = ["/page.js", "/api/v1/server", "/api/v1/server", "/api/v1/server"]
    answered = [ask(layer, path, key=OLD)[0] for path in [*paths, "/page.js"]]
    assert answered == [200, 200, 200, 429, 200]


def test_an_ipv4_address_an_ipv6_socket_gives_counts_as_itself() -> None:
    layer = layer_of(App(), request_limit=1)
    addresses = ["::ffff:192.0.2.1", "192.0.2.1", "::ffff:192.0.2.2"]
    assert [ask(layer, address=a)[0] for a in addresses] == [200, 429, 200]


def test_a_forwarded_ipv6_client_is_counted_by_its_network() -> None:
    app = App()
    layer = layer_of(app, job_limit=1)
    jobs = {"path": "/api/v1/jobs", "method": "POST", "address": "127.0.0.1"}
    hops = ["2001:db8:1:2::1", "[2001:db8:1:2::2]:4711"]
    assert [ask(layer, **jobs, x_forwarded_for=h)[0] for h in hops] == [200, 429]
    assert app.scopes[1]["client"] == ("2001:db8:1:2::2", 0)


def test_a_third_job_of_a_client_is_refused() -> None:
    layer = layer_of(App(), clients=CLIENTS)
    jobs = {"path": "/api/v1/jobs", "method": "POST"}
    asked = [ask(layer, **jobs, key=OLD) for _ in range(3)]
    assert [status for status, _, _ in asked] == [200, 200, 429]
    assert _reason(asked[2]) == (429, "rate_limited", "job_limit")
    assert ask(layer, **jobs, key=TOOL)[0] == 200


def test_a_problem_speaks_polish_to_who_asks() -> None:
    layer = layer_of(App(), clients=CLIENTS)
    _, headers, body = ask(layer, accept_language="pl-PL,en;q=0.5")
    assert headers["content-language"] == "pl"
    assert body["title"] == "Wymagane uwierzytelnienie"
    assert body["detail"] == "Żądanie nie zawiera klucza klienta"
    _, headers, body = ask(layer, accept_language="de,pl;q=0.5")
    assert (headers["content-language"], body["title"]) == (
        "en",
        "Authentication required",
    )


def test_a_mounted_app_is_checked_below_its_prefix() -> None:
    seen: list[str] = []

    def keyed(method: str, path: str) -> bool:
        seen.append(path)
        return False

    layer = layer_of(App(), is_keyed_run=keyed)
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": "/tool/api/v1/x",
        "root_path": "/tool",
        "headers": [],
    }

    async def nothing(*_: Any) -> Any:
        return {}

    asyncio.run(layer(scope, nothing, nothing))
    assert seen == ["/api/v1/x"]


def test_a_websocket_without_a_key_is_closed_and_a_lifespan_passes() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS)
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {}

    asyncio.run(layer({"type": "websocket", "path": "/", "headers": []}, receive, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert app.scopes == []
    asyncio.run(layer({"type": "lifespan"}, receive, send))
    assert [scope["type"] for scope in app.scopes] == ["lifespan"]


def test_a_connection_the_layer_does_not_know_never_passes() -> None:
    app = App()

    async def nothing(*_: Any) -> Any:
        return {}

    scope = {"type": "webtransport", "path": "/health", "headers": []}
    with pytest.raises(ValueError, match="webtransport"):
        asyncio.run(layer_of(app, clients=CLIENTS)(scope, nothing, nothing))
    assert app.scopes == []


def test_a_request_beside_the_layer_has_no_caller() -> None:
    with pytest.raises(LookupError):
        caller({"type": "http"})
