"""The suite passes on a server that conforms and names what a broken one breaks."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tuga import (
    ClientKeys,
    JobSlot,
    Layer,
    Problem,
    Service,
    absolute_link,
    caller,
    problem,
)
from tuga.testing import CASES, Report, Server, assert_conforms, run

OLD, NEW, RUN_KEY = "a" * 64, "b" * 64, "0123456789abcdef" * 4
KEYED = {("POST", "/api/v1/store/sync"), ("GET", "/api/v1/store/export")}
SERVICE = Service(tool="gamma", version="1.2.3", capabilities=("series",))

App = Callable[[Any, Any, Any], Any]


def _document() -> dict[str, Any]:
    keyed: list[dict[str, list[str]]] = [{"RunKey": []}]
    return {
        "openapi": "3.1.0",
        "servers": [{"url": "../v1"}],
        "components": {
            "securitySchemes": {
                "RunKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"}
            }
        },
        "paths": {
            "/store/sync": {"post": {"security": keyed}},
            "/store/export": {"get": {"security": keyed}},
            "/jobs": {"post": {"security": [*keyed, {}]}},
        },
    }


class Toy:
    """A server's app inside the layer; `flaws` are the rules it breaks."""

    def __init__(self, *flaws: str) -> None:
        self.flaws = set(flaws)
        self.jobs: list[JobSlot] = []
        self.ran: list[str] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        method, path = scope["method"], scope["path"]
        method = "GET" if method == "HEAD" else method
        # as Starlette up to 1.10 matches a route: also before a last newline
        for keyed_method, keyed_path in KEYED:
            if method == keyed_method and re.match(f"{keyed_path}$", path):
                self.ran.append(path)
                await self._send(send, 200, {"ran": path})
                return
        if path == "/api/v1/openapi.json":
            document = _document()
            if "openapi" in self.flaws:
                document["paths"]["/api/v1/series"] = {}
            await self._send(send, 200, document)
        elif (method, path) == ("POST", "/api/v1/jobs"):
            await self._job(scope, receive, send)
        elif method == "POST" and path.endswith("/cancel"):
            self.jobs.pop().release()
            await self._send(send, 202, {})
        elif path == "/ogcapi/":
            host = dict(scope["headers"]).get(b"host", b"").decode()
            link = absolute_link(scope, "/ogcapi/collections")
            if "prefix" in self.flaws:
                link = f"http://{host}/ogcapi/collections"
            await self._send(send, 200, {"links": [{"href": link}]})
        elif "page" in self.flaws and path == "/api/v1/feedback":
            await self._send(send, 200, {})
        elif "problem" in self.flaws:
            await self._send(send, 404, {"detail": "Not Found"})
        else:
            missing: Problem = problem(
                scope, "not_found", "No such route", reason="unknown_route"
            )
            await missing(scope, receive, send)

    async def _job(self, scope: Any, receive: Any, send: Any) -> None:
        body = b""
        while (message := await receive()).get("more_body"):
            body += message["body"]
        who = caller(scope)
        if json.loads(body)["command"] == "store sync" and "job" not in self.flaws:
            refused = who.run_refused(scope)
            if refused is not None:
                await refused(scope, receive, send)
                return
        slot = who.start_job()
        if slot is None:
            await who.job_limit_reached(scope)(scope, receive, send)
            return
        self.jobs.append(slot)
        place = "jobs/1" if "location" not in self.flaws else "/api/v1/jobs/1"
        await self._send(send, 202, {}, (b"location", place.encode()))

    @staticmethod
    async def _send(send: Any, status: int, body: Any, *headers: Any) -> None:
        kind = (b"content-type", b"application/json")
        start = {"type": "http.response.start", "status": status}
        await send({**start, "headers": [kind, *headers]})
        await send({"type": "http.response.body", "body": json.dumps(body).encode()})


def _layer(app: App, *, front: bool = True, **settings: Any) -> Layer:
    keys = [f"latarnik {key}" for key in settings.pop("keys", (OLD, NEW))]
    given = {
        "service": SERVICE,
        "clients": ClientKeys.parse(keys, Path("test.key")) if front else None,
        "run_key": RUN_KEY,
        "is_keyed_run": lambda method, path: (method, path) in KEYED,
        "request_limit": 100,
    }
    return Layer(app, **{**given, **settings})


def _server(toy: Toy | None = None, **more: Any) -> Server:
    toy = toy or Toy()
    settings = more.pop("settings", {})
    given = {
        "app": _layer(toy, **settings),
        "keys": (OLD, NEW),
        "request_limit": 100,
        "local": _layer(toy, front=False, **settings),
        "failing": _layer(toy, checks={"store_unavailable": lambda: False}),
        "run_key": RUN_KEY,
        "job": {"command": "series long"},
        "keyed_job": {"command": "store sync"},
        "ogcapi": "/ogcapi/",
    }
    return Server(**{**given, **more})


def test_a_server_that_conforms_passes_every_case() -> None:
    toy = Toy()
    report = assert_conforms(_server(toy))
    assert [result.case for result in report.results] == list(CASES)
    assert {result.outcome for result in report.results} == {"passed"}, str(report)
    assert toy.ran == []  # no case ran a keyed run
    assert toy.jobs == []


# --- one broken server per case -------------------------------------------------------


def _wrapped(around: Callable[[App, Any, Any, Any], Any]) -> Server:
    """Return a server whose apps are called through `around`."""
    toy = Toy()
    return _server(
        app=_wrap(_layer(toy), around), local=_wrap(_layer(toy, front=False), around)
    )


def _header(scope: Any, name: bytes) -> bytes | None:
    found: bytes | None = dict(scope["headers"]).get(name)
    return found


async def _past_the_layer(app: App, scope: Any, receive: Any, send: Any) -> None:
    # the layer before its paths were checked for control characters
    if scope["path"].endswith("\n"):
        await Toy()(scope, receive, send)
    else:
        await app(scope, receive, send)


async def _open_admin(app: App, scope: Any, receive: Any, send: Any) -> None:
    outside = scope["path"].startswith("/api/admin/")
    await (Toy() if outside else app)(scope, receive, send)


async def _any_key(app: App, scope: Any, receive: Any, send: Any) -> None:
    headers = [
        (n, b"Bearer " + OLD.encode() if n == b"authorization" else v)
        for n, v in scope["headers"]
    ]
    await app({**scope, "headers": headers}, receive, send)


async def _open_head(app: App, scope: Any, receive: Any, send: Any) -> None:
    run = scope["method"] == "HEAD" and scope["path"] == "/api/v1/store/export"
    await (Toy() if run else app)(scope, receive, send)


async def _believed_host(app: App, scope: Any, receive: Any, send: Any) -> None:
    forged = _header(scope, b"x-forwarded-host")
    headers = [
        (n, forged or v) if n == b"host" else (n, v) for n, v in scope["headers"]
    ]
    await app({**scope, "headers": headers}, receive, send)


async def _believed_address(app: App, scope: Any, receive: Any, send: Any) -> None:
    said = _header(scope, b"x-forwarded-for")
    client = (said.decode(), 0) if said else scope["client"]
    await app({**scope, "client": client}, receive, send)


async def _logged_key(app: App, scope: Any, receive: Any, send: Any) -> None:
    logging.getLogger("gamma").debug("asked with %s", scope["headers"])
    await app(scope, receive, send)


async def _stored_health(app: App, scope: Any, receive: Any, send: Any) -> None:
    async def sent(message: Any) -> None:
        if "headers" in message and scope["path"] == "/health":
            kept = [h for h in message["headers"] if h[0] != b"cache-control"]
            message = {**message, "headers": kept}
        await send(message)

    await app(scope, receive, sent)


async def _any_host(app: App, scope: Any, receive: Any, send: Any) -> None:
    named = _header(scope, b"host") == b"suite.example"
    headers = [
        (n, b"localhost" if n == b"host" and not named else v)
        for n, v in scope["headers"]
    ]
    await app({**scope, "headers": headers}, receive, send)


async def _any_site(app: App, scope: Any, receive: Any, send: Any) -> None:
    told = (b"sec-fetch-site", b"origin")
    headers = [pair for pair in scope["headers"] if pair[0] not in told]
    await app({**scope, "headers": headers}, receive, send)


async def _any_body(app: App, scope: Any, receive: Any, send: Any) -> None:
    headers = [pair for pair in scope["headers"] if pair[0] != b"content-type"]
    headers.append((b"content-type", b"application/json"))
    await app({**scope, "headers": headers}, receive, send)


def _answers(path: str, method: str, change: Callable[[Any], Any]) -> Any:
    """Change what the apps answer to one request: its status or its JSON body."""

    async def around(app: App, scope: Any, receive: Any, send: Any) -> None:
        async def sent(message: Any) -> None:
            if (scope["path"], scope["method"]) == (path, method):
                message = change(message)
            await send(message)

        await app(scope, receive, sent)

    return around


def _wrap(app: App, around: Any) -> App:
    async def wrapped(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            raise ValueError("no lifespan")
        await around(app, scope, receive, send)

    return wrapped


def _of_version(version: str | None) -> Callable[[Any], Any]:
    def change(message: Any) -> Any:
        if message.get("body"):
            body = {**json.loads(message["body"]), "version": version}
            body = {name: value for name, value in body.items() if value is not None}
            return {**message, "body": json.dumps(body).encode()}
        # the body's length changes
        headers = [h for h in message.get("headers", []) if h[0] != b"content-length"]
        return {**message, "headers": headers} if "headers" in message else message

    return change


def _works(message: Any) -> Any:
    return {**message, "status": 200} if "status" in message else message


def _counted_health() -> Any:
    asked = 0

    async def around(app: App, scope: Any, receive: Any, send: Any) -> None:
        nonlocal asked
        asked += scope["path"] == "/health"
        if scope["path"] == "/health" and asked > 50:
            await Toy._send(send, 429, {})
        else:
            await app(scope, receive, send)

    return around


BROKEN: dict[str, tuple[Callable[[], Server], set[str]]] = {
    "openapi": (lambda: _server(Toy("openapi")), set()),
    "server_document": (
        lambda: _server(
            settings={
                "service": Service(tool="gamma", version="1.2.3", capabilities=("A B",))
            }
        ),
        set(),
    ),
    "server_names_no_gui": (
        lambda: _server(
            settings={"service": Service(tool="gamma", version="1.2.3", gui="../../")}
        ),
        set(),
    ),
    "page_routes": (lambda: _server(Toy("page")), set()),
    "unknown_path": (lambda: _server(Toy("problem")), set()),
    "health": (lambda: _wrapped(_stored_health), set()),
    "health_failed": (lambda: _server(failing=_layer(Toy())), set()),
    "key_missing": (lambda: _wrapped(_open_admin), set()),
    "key_wrong": (lambda: _wrapped(_any_key), {"request_limit"}),
    "key_rotation": (
        lambda: _server(app=_layer(Toy(), keys=(OLD,))),
        {"request_limit"},
    ),
    "keyed_run_front": (
        lambda: _server(app=_layer(Toy(), is_keyed_run=lambda method, path: False)),
        {"keyed_run_head", "keyed_run_other_path"},
    ),
    "keyed_run_local": (
        lambda: _server(
            local=_layer(Toy(), front=False, is_keyed_run=lambda method, path: False)
        ),
        {"keyed_run_head", "keyed_run_other_path"},
    ),
    "keyed_run_head": (lambda: _wrapped(_open_head), {"keyed_run_other_path"}),
    "keyed_run_other_path": (lambda: _wrapped(_past_the_layer), set()),
    "keyed_job": (lambda: _server(Toy("job")), {"job_limit"}),
    "job_limit": (lambda: _server(settings={"job_limit": 3}), set()),
    "forwarded_host": (lambda: _wrapped(_believed_host), set()),
    "forwarded_prefix": (lambda: _server(Toy("prefix")), set()),
    "foreign_host": (lambda: _wrapped(_any_host), set()),
    "cross_site_write": (lambda: _wrapped(_any_site), set()),
    "content_type": (lambda: _wrapped(_any_body), set()),
    "request_limit": (lambda: _server(app=_layer(Toy(), request_limit=500)), set()),
    "forwarded_for": (lambda: _wrapped(_believed_address), set()),
    "health_unlimited": (lambda: _wrapped(_counted_health()), set()),
    "no_key_in_logs": (lambda: _wrapped(_logged_key), set()),
}


@pytest.mark.parametrize("case", CASES)
def test_a_broken_server_fails_the_case_of_its_rule(case: str) -> None:
    make, also = BROKEN[case]
    report = run(make())
    assert case in report.failed, str(report)
    assert set(report.failed) <= {case, *also}, str(report)


_FAILING: dict[str, Any] = {"checks": {"store_unavailable": lambda: False}}
SUBTLE: dict[str, tuple[str, Callable[[], Server], str]] = {
    "another version of the app with a key file": (
        "health",
        lambda: _server(
            app=_wrap(_layer(Toy()), _answers("/health", "GET", _of_version("9")))
        ),
        "of the app with a key file has the version '9', not '1.2.3'",
    ),
    "another version of the app without one": (
        "health",
        lambda: _server(
            local=_wrap(
                _layer(Toy(), front=False), _answers("/health", "GET", _of_version("9"))
            )
        ),
        "of the app with no key file has the version '9', not '1.2.3'",
    ),
    "a failure without a version": (
        "health_failed",
        lambda: _server(
            failing=_wrap(
                _layer(Toy(), **_FAILING), _answers("/health", "GET", _of_version(None))
            )
        ),
        "a failed /health has the version None",
    ),
    "a failure that HEAD hides": (
        "health_failed",
        lambda: _server(
            failing=_wrap(
                _layer(Toy(), **_FAILING), _answers("/health", "HEAD", _works)
            )
        ),
        "HEAD /health answers 200",
    ),
    "a lower limit of a client": (
        "request_limit",
        lambda: _server(app=_layer(Toy(), request_limit=50)),
        "requests, not 100",
    ),
    "a lower limit of an address": (
        "forwarded_for",
        lambda: _server(local=_layer(Toy(), front=False, request_limit=99)),
        "an address is refused after 99 requests, not 100",
    ),
    "an API from the root": (
        "server_document",
        lambda: _server(
            settings={
                "service": Service(tool="gamma", version="1.2.3", api={"1": "/api/v1"})
            }
        ),
        "its api '/api/v1' does not lead to /api/v1 behind a prefix",
    ),
}


@pytest.mark.parametrize("fault", SUBTLE)
def test_a_fault_of_one_app_or_method_is_found(fault: str) -> None:
    case, make, told = SUBTLE[fault]
    report = run(make())
    assert case in report.failed, str(report)
    assert told in str(report)
    if "lower limit" not in fault:  # a lower one also refuses the cases before
        assert report.failed == (case,), str(report)


def test_a_failure_is_told_with_its_rule() -> None:
    with pytest.raises(AssertionError) as caught:
        assert_conforms(_wrapped(_past_the_layer))
    text = str(caught.value)
    assert "1 case(s) of AGI §6 failed" in text
    assert "keyed_run_other_path: POST /api/v1/store/sync%0A reaches the run" in text


def test_an_absolute_place_of_a_job_is_a_fault() -> None:
    assert run(_server(Toy("location"))).failed == ("job_limit",)


# --- what a server does not have, or leaves out ---------------------------------------


def test_what_a_server_lacks_is_skipped_by_name_and_told() -> None:
    class Small(Toy):
        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope["path"] == "/api/v1/openapi.json":
                await self._send(send, 200, {**_document(), "paths": {}})
            else:
                await super().__call__(scope, receive, send)

    report: Report = assert_conforms(
        Server(app=_layer(Small()), keys=(OLD, NEW), request_limit=100)
    )
    assert set(report.skipped) == {
        "health_failed",
        "keyed_run_front",
        "keyed_run_local",
        "keyed_run_head",
        "keyed_run_other_path",
        "keyed_job",
        "job_limit",
        "forwarded_host",
        "forwarded_prefix",
        "forwarded_for",
        "foreign_host",
        "cross_site_write",
    }
    assert all(report.skipped.values())


def test_a_case_is_left_out_by_its_name_with_a_reason() -> None:
    reason = "its page is served beside the API until the next major"
    broken = Toy("page")
    report = assert_conforms(_server(broken, skip={"page_routes": reason}))
    assert report.skipped == {"page_routes": reason}
    assert f"skipped page_routes: {reason}" in str(report)
    with pytest.raises(ValueError, match="no such case: pages"):
        run(_server(skip={"pages": reason}))
    with pytest.raises(ValueError, match="at least 100"):
        run(_server(request_limit=10))


def test_an_app_lives_around_its_cases_and_its_errors_are_told() -> None:
    lived: list[str] = []
    layer = _layer(Toy())

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            lived.append((await receive())["type"])
            await send({"type": "lifespan.startup.complete"})
            lived.append((await receive())["type"])
            await send({"type": "lifespan.shutdown.complete"})
        elif scope["path"] == "/ogcapi/" and lived == ["lifespan.startup"]:
            raise OSError("no collections")
        else:
            await layer(scope, receive, send)

    report = run(_server(app=app))
    assert lived == ["lifespan.startup", "lifespan.shutdown"]
    assert "forwarded_host" in report.failed
    assert "the app raised OSError: no collections" in str(report)


def test_an_app_that_does_not_start_is_not_judged() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await receive()
        await send({"type": "lifespan.startup.failed", "message": "no store"})

    with pytest.raises(RuntimeError, match="does not start"):
        run(_server(app=app))


def test_a_key_in_a_log_file_is_found(tmp_path: Path) -> None:
    (tmp_path / "access.jsonl").write_text(f'{{"key": "{NEW}"}}\n', encoding="utf-8")
    report = run(_server(logs=tmp_path))
    assert report.failed == ("no_key_in_logs",)
    assert NEW not in str(report)


def test_without_its_extra_the_suite_names_it() -> None:
    code = (
        "import sys; sys.modules['jsonschema'] = None\n"
        "import tuga\n"
        "try: import tuga.testing\n"
        "except tuga.TugaError as error: print(error.code, error.message)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.startswith("missing_dependency ")
    assert "tuga[testing]" in done.stdout
