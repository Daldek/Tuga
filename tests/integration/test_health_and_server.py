"""`/health` and `nogat-server/1`, which the layer answers (AGI-6.7, AGI-6.11)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from importlib.resources import files
from typing import Any

import pytest
from asgi_client import CLIENTS, OLD, SERVICE, App, ask, layer_of
from jsonschema import Draft202012Validator

from tuga import Health, Service, server_document
from tuga._server import Checks

SCHEMA = files("tuga") / "schemas" / "nogat" / "server-1.schema.json"
VALIDATOR = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def _works() -> bool:
    return True


async def _fails() -> bool:
    return False


async def _raises() -> bool:
    raise OSError("no route to db-7")


def test_a_server_that_works_says_so_without_a_key() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS, checks={"store_unavailable": _works})
    status, headers, body = ask(layer, "/health")
    assert status == 200
    assert body == {"status": "ok", "app": "gamma", "version": "1.2.3"}
    assert headers["cache-control"] == "no-store"
    assert headers["content-type"] == "application/json"
    head = ask(layer, "/health", method="HEAD")
    assert head == (200, headers, {})
    assert app.scopes == []


@pytest.mark.parametrize("check", [_fails, _raises])
def test_a_dependency_that_fails_is_named_and_its_error_only_logged(
    check: Any, caplog: pytest.LogCaptureFixture
) -> None:
    checks = {"store_unavailable": _works, "database_unavailable": check}
    with caplog.at_level(logging.ERROR, logger="tuga"):
        answer = ask(layer_of(App(), clients=CLIENTS, checks=checks), "/health")
    assert answer[0] == 503
    assert answer[1]["cache-control"] == "no-store"
    assert answer[2] == {
        "status": "failed",
        "app": "gamma",
        "version": "1.2.3",
        "reason": "database_unavailable",
    }
    assert ("no route to db-7" in caplog.text) is (check is _raises)


async def _at_once(layer: Any, count: int) -> list[int]:
    """Send `count` requests for `/health` at one time; return their statuses."""

    async def one() -> int:
        got: list[Any] = []

        async def send(message: Any) -> None:
            got.append(message)

        async def receive() -> Any:
            return {}

        scope = {"type": "http", "method": "GET", "path": "/health", "headers": []}
        await layer(scope, receive, send)
        return int(got[0]["status"])

    return await asyncio.gather(*(one() for _ in range(count)))


def test_requests_at_one_time_share_one_run_of_the_checks() -> None:
    ran = 0

    async def check() -> bool:
        nonlocal ran
        ran += 1
        await asyncio.sleep(0.01)
        return True

    layer = layer_of(App(), checks={"database_unavailable": check})

    async def main() -> list[int]:
        return [*await _at_once(layer, 200), *await _at_once(layer, 5)]

    assert asyncio.run(main()) == [200] * 205
    assert ran == 1


def test_a_check_that_blocks_holds_up_no_other_request() -> None:
    let_go = threading.Event()

    def check() -> bool:
        return let_go.wait(10)

    layer = layer_of(App(), checks={"database_unavailable": check})

    async def main() -> list[int]:
        health = asyncio.create_task(_at_once(layer, 3))
        await asyncio.sleep(0.05)
        assert not health.done()
        let_go.set()  # reached at once only while the check runs elsewhere
        return await health

    began = time.monotonic()
    assert asyncio.run(main()) == [200] * 3
    assert time.monotonic() - began < 5


def test_a_dependency_is_asked_again_and_logged_when_it_changes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = 0.0
    works = False

    async def check() -> bool:
        if not works:
            raise OSError("no route to db-7")
        return True

    checks = Checks({"database_unavailable": check}, clock=lambda: now)

    async def main() -> list[str | None]:
        nonlocal now, works
        got = []
        for second in range(6):
            now, works = float(second), second >= 3
            got.append((await checks.state()).reason)
        return got

    with caplog.at_level(logging.INFO, logger="tuga"):
        reasons = asyncio.run(main())
    assert reasons == ["database_unavailable"] * 3 + [None] * 3
    assert [record.message for record in caplog.records] == [
        "The check of database_unavailable failed",
        "The check of database_unavailable passes again",
    ]


def test_a_mounted_server_answers_below_its_prefix() -> None:
    layer = layer_of(App(), clients=CLIENTS)
    mounted = {"root_path": "/gamma"}
    assert ask(layer, "/gamma/health", more=mounted)[0] == 200
    assert ask(layer, "/other/health", more=mounted)[0] == 401


def test_a_front_answers_for_the_host_asked_for() -> None:
    states = {
        "ok.example": Health(more={"site": "gamma", "status": "ignored"}),
        "down.example": Health("unreachable", retry_after=60),
    }
    app = App()
    layer = layer_of(app, front_health=lambda host: states.get(host, Health()))
    status, headers, body = ask(layer, "/health", host="Down.example:443")
    assert (status, headers["retry-after"]) == (503, "60")
    assert (body["status"], body["reason"]) == ("failed", "unreachable")
    status, _, body = ask(layer, "/health", host="ok.example")
    assert (status, body["status"], body["site"]) == (200, "ok", "gamma")
    assert ask(layer, "/health")[0] == 200
    # its document is of the whole deployment: its own to answer
    ask(layer, "/api/v1/server")
    assert [scope["path"] for scope in app.scopes] == ["/api/v1/server"]


def test_a_server_describes_itself() -> None:
    app = App()
    layer = layer_of(app, clients=CLIENTS)
    assert ask(layer, "/api/v1/server")[0] == 401
    status, headers, body = ask(layer, "/api/v1/server", key=OLD)
    assert (status, headers["cache-control"]) == (200, "no-cache")
    assert body == {
        "schema": "nogat-server/1",
        "services": [
            {
                "tool": "gamma",
                "version": "1.2.3",
                "api": {"1": "/api/v1"},
                "capabilities": ["series"],
            }
        ],
    }
    VALIDATOR.validate(body)
    assert app.scopes == []
    assert ask(layer, "/api/v1/server", key=OLD, method="POST")[0] == 200
    assert len(app.scopes) == 1  # another method is the app's to refuse


def test_the_document_of_a_front_is_valid() -> None:
    whole = Service(
        tool="delta",
        version="2.0.0",
        api={"1": "https://delta.example/api/v1", "2": "https://delta.example/api/v2"},
        ogcapi="https://delta.example/ogcapi/",
        gui="https://delta.example/",
        instance={"title": "Delta"},
        terms={"url": "https://delta.example/terms.html", "version": "1.1"},
        attribution=("Źródło danych: dostawca",),
        terms_notice=("Regulamin dostawcy",),
        state="unreachable",
    )
    document = server_document([SERVICE, whole], release_set="v0.1.0", flows=["flow"])
    VALIDATOR.validate(document)
    assert [service["tool"] for service in document["services"]] == ["gamma", "delta"]
    assert document["release_set"] == "v0.1.0"
