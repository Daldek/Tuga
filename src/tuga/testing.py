"""The conformance suite: a server runs Nogat's AGI §6 against itself in its tests.

A server that takes the layer describes itself in a `Server` and calls
`assert_conforms`. Each rule is a named case; one that does not hold for the server is
left out by its name, with a reason that the report repeats. The suite calls the ASGI
apps in this process, opens no connection and starts no keyed run of a server that
refuses it. Needs ``tuga[testing]``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import cached_property
from importlib.resources import files
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urljoin, urlsplit

from tuga._asgi import ASGIApp
from tuga._errors import TugaError, registry

try:
    import httpx
    from jsonschema import Draft202012Validator
except ImportError as _missing:
    raise TugaError(
        "missing_dependency",
        f"tuga.testing needs {_missing.name}: install tuga[testing]",
        {"reason": "extra_missing", "extra": "testing"},
    ) from None

from tuga.client import Address, Answer, ServiceClient

__all__ = ["CASES", "Report", "Result", "Server", "assert_conforms", "run"]

Route = tuple[str, str]

_WRONG: Final = "f" * 64
_HOST: Final = "suite.example"  # a front's; without a key a server knows its own
_LOCAL: Final = "localhost"
_EVIL: Final = "evil.example"
_REFUSED: Final = frozenset({307, 308, 401, 403, 404, 405})
_PAGE_ONLY: Final = (  # DEV-15.22: a page's own routes are under /api/
    ("POST", "/api/v1/feedback"),
    ("POST", "/api/v1/stats/visit"),
    ("GET", "/api/v1/admin"),
    ("GET", "/api/v1/gui"),
)


@dataclass(frozen=True, kw_only=True)
class Server:
    """A server under test and what the suite cannot see from outside.

    Each app is made as in production, but with a temporary store: the suite calls it.
    What a server does not have stays at its default, and its cases are reported as
    skipped.

    Attributes
    ----------
    app : ASGI application
        The server with a key file.
    keys : tuple of (str, str)
        Two keys of one client in that file, as during a rotation.
    request_limit : int
        The app's `request_limit`, at least 100, in a window of a minute or more.
    local : ASGI application, optional
        The same server without a key file, trusting no proxy but ``127.0.0.1``.
    failing : ASGI application, optional
        The same server, with a key file or without, while a dependency it owns fails.
    run_key : str, optional
        The run key of `app` and `local`.
    keyed_runs : sequence of (str, str), optional
        The method and the path of routes whose ``rest.key`` is true, beside those the
        OpenAPI document names by their ``X-API-Key``.
    job, keyed_job : Mapping, optional
        The body of ``POST /api/v1/jobs`` for a job that runs until it is cancelled,
        and for a command whose ``rest.key`` is true.
    job_limit : int, optional
        The app's `job_limit`.
    ogcapi : str, optional
        A path of the OGC API whose JSON document holds absolute links.
    logs : Path, optional
        A directory the server writes its logs into.
    skip : Mapping, optional
        Cases that do not hold for this server, by their name, with the reason.
    """

    app: ASGIApp
    keys: tuple[str, str]
    request_limit: int = 300
    local: ASGIApp | None = None
    failing: ASGIApp | None = None
    run_key: str | None = None
    keyed_runs: Sequence[Route] = ()
    job: Mapping[str, Any] | None = None
    keyed_job: Mapping[str, Any] | None = None
    job_limit: int = 2
    ogcapi: str | None = None
    logs: Path | None = None
    skip: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    """The outcome of one case; ``detail`` says why it failed or was skipped."""

    case: str
    outcome: Literal["passed", "failed", "skipped"]
    detail: str = ""


@dataclass(frozen=True)
class Report:
    """The results of every case in their order; as text one line each."""

    results: tuple[Result, ...]

    @property
    def failed(self) -> tuple[str, ...]:
        """The names of the cases that failed."""
        return tuple(r.case for r in self.results if r.outcome == "failed")

    @property
    def skipped(self) -> dict[str, str]:
        """The cases that did not run, each with its reason."""
        return {r.case: r.detail for r in self.results if r.outcome == "skipped"}

    def __str__(self) -> str:
        """Return a line per case."""
        return "\n".join(
            f"{r.outcome:7} {r.case}" + (f": {r.detail}" if r.detail else "")
            for r in self.results
        )


def assert_conforms(server: Server) -> Report:
    """Run every case; raise `AssertionError` with the report when one failed."""
    report = run(server)
    if report.failed:
        raise AssertionError(f"{len(report.failed)} case(s) of AGI §6 failed\n{report}")
    return report


def run(server: Server) -> Report:
    """Run every case against a server and return the report.

    Call it from a test that is no coroutine: the suite runs its own event loop, with
    the lifespan of each app around it.
    """
    unknown = sorted(set(server.skip) - set(CASES))
    if unknown:
        raise ValueError(f"no such case: {', '.join(unknown)}")
    if server.request_limit < 100:
        raise ValueError("request_limit must be at least 100: the cases need requests")
    return asyncio.run(_run(server))


# --- the machinery --------------------------------------------------------------------


class _Failed(Exception):
    """A rule the server breaks."""


class _Skipped(Exception):
    """A rule about something the server does not have."""


class _Records(logging.Handler):
    """Every log record of the run as text."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter("%(name)s %(message)s"))
        self.texts: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.texts.append(f"{self.format(record)} {record.__dict__}")


@dataclass
class _Suite:
    """What the cases share: the server, its answers so far and the log."""

    server: Server
    records: _Records
    peers: int = 0
    sent: int = 0  # requests of the client to the app, all that its limit may count
    keyed: tuple[Route, ...] = ()

    async def ask(
        self,
        method: str,
        path: str,
        *,
        app: ASGIApp | None = None,
        key: str | None = None,
        peer: str | None = None,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
        content: bytes = b"",
    ) -> Answer:
        """Send a request; without `peer` from an address no other request had."""
        if peer is None:
            self.peers += 1
            peer = f"198.51.{self.peers >> 8 & 255}.{self.peers & 255}"
        transport = httpx.ASGITransport(app or self.server.app, client=(peer, 4711))
        address = Address("suite", "suite", f"http://{_HOST if key else _LOCAL}")
        client = ServiceClient("suite", address, key=key, transport=transport)
        if app is None and key in self.server.keys and path != "/health":
            self.sent += 1
        return await client.request(
            method, path, headers=headers or {}, json=body, content=content
        )

    async def front(self, method: str, path: str, **more: Any) -> Answer:
        """Send a request with the client's first key."""
        return await self.ask(method, path, key=self.server.keys[0], **more)

    @cached_property
    def local(self) -> ASGIApp:
        """The server without a key file."""
        if self.server.local is None:
            raise _Skipped("the suite was given no app without a key file (`local`)")
        return self.server.local


def _that(holds: object, broken: str) -> None:
    if not holds:
        raise _Failed(broken)


def _json(answer: Answer, what: str) -> Any:
    try:
        return answer.json()
    except ValueError:
        raise _Failed(f"{what} answers {answer.status} without JSON") from None


def _problem(
    answer: Answer, status: int, code: str, what: str, reason: str | None = None
) -> dict[str, Any]:
    """Check a problem document (AGI-6.3, AGI-6.4) and return it."""
    got = answer.status
    _that(got == status, f"{what} answers {got}, not {status}")
    kind = (answer.header("content-type") or "").partition(";")[0]
    _that(kind == "application/problem+json", f"{what} answers {kind or 'no type'}")
    body = _json(answer, what)
    if not isinstance(body, dict):
        raise _Failed(f"{what} answers no JSON object")
    _that(body.get("code") == code, f"{what} has the code {body.get('code')!r}")
    _that(body.get("status") == status, f"{what} has another status in its body")
    for name in ("type", "title", "detail", "instance"):
        _that(isinstance(body.get(name), str), f"{what} has no {name}")
    _that(answer.header("content-language"), f"{what} has no Content-Language")
    if reason is not None:
        details = body.get("details")
        told = details.get("reason") if isinstance(details, dict) else None
        _that(told == reason, f"{what} has the reason {told!r}, not {reason!r}")
    return body


@asynccontextmanager
async def _living(app: ASGIApp) -> AsyncIterator[None]:
    """Run an app's lifespan around the cases, where it has one."""
    said: asyncio.Queue[Any] = asyncio.Queue()
    told: asyncio.Queue[Any] = asyncio.Queue()
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    life = asyncio.ensure_future(app(scope, told.get, said.put))

    async def heard() -> str | None:
        """Return what the app says next, None once it is over."""
        saying = asyncio.ensure_future(said.get())
        await asyncio.wait({saying, life}, return_when=asyncio.FIRST_COMPLETED)
        if saying.done():
            return str(saying.result()["type"])
        saying.cancel()
        return None

    await told.put({"type": "lifespan.startup"})
    if await heard() == "lifespan.startup.failed":
        await asyncio.wait({life})
        raise RuntimeError("the app does not start: its lifespan failed")
    try:
        yield
    finally:
        await told.put({"type": "lifespan.shutdown"})
        if not life.done():
            await heard()
        life.cancel()
        await asyncio.wait({life})
        if not life.cancelled():
            life.exception()  # an app without a lifespan raises, which ASGI allows


async def _run(server: Server) -> Report:
    records = _Records()
    root = logging.getLogger()
    level = root.level
    root.addHandler(records)
    root.setLevel(logging.DEBUG)
    suite = _Suite(server, records)
    apps = [a for a in (server.app, server.local, server.failing) if a is not None]
    try:
        return Report(tuple(await _in_life(suite, apps)))
    finally:
        root.setLevel(level)
        root.removeHandler(records)


async def _in_life(suite: _Suite, apps: list[ASGIApp]) -> list[Result]:
    if apps:
        async with _living(apps[0]):
            return await _in_life(suite, apps[1:])
    suite.keyed = await _keyed_routes(suite)
    return [await _result(suite, name, case) for name, case in _CASES.items()]


async def _result(suite: _Suite, name: str, case: Case) -> Result:
    left_out = suite.server.skip.get(name)
    if left_out is not None:
        return Result(name, "skipped", left_out)
    try:
        await case(suite)
    except _Skipped as reason:
        return Result(name, "skipped", str(reason))
    except _Failed as broken:
        return Result(name, "failed", str(broken))
    except Exception as error:  # the app's own: the next cases still run
        return Result(name, "failed", f"the app raised {type(error).__name__}: {error}")
    return Result(name, "passed")


async def _keyed_routes(suite: _Suite) -> tuple[Route, ...]:
    """Return the keyed routes the server names and those its document does."""
    named = dict.fromkeys(suite.server.keyed_runs)
    try:
        document = (await suite.front("GET", "/api/v1/openapi.json")).json()
        schemes = document["components"]["securitySchemes"]
        run_keys = {
            name
            for name, scheme in schemes.items()
            if scheme.get("type") == "apiKey"
            and scheme.get("in") == "header"
            and str(scheme.get("name")).lower() == "x-api-key"
        }
        for path, item in document["paths"].items():
            for method, operation in item.items():
                needs = isinstance(operation, dict) and operation.get(
                    "security", document.get("security")
                )
                # one alternative without the key makes it no keyed route
                if needs and all(run_keys & set(option) for option in needs):
                    filled = re.sub(r"\{[^}]*\}", "x", path)
                    named[(method.upper(), f"/api/v1{filled}")] = None
    except Exception:  # the case `openapi` tells what is wrong with the document
        pass
    return tuple(named)


# --- the cases ------------------------------------------------------------------------

Case = Callable[[_Suite], Awaitable[None]]


async def _openapi(suite: _Suite) -> None:
    """AGI-6.2: OpenAPI 3.1 at one path, right behind a prefix."""
    what = "GET /api/v1/openapi.json"
    answer = await suite.front("GET", "/api/v1/openapi.json")
    _that(answer.status == 200, f"{what} answers {answer.status}")
    document = _json(answer, what)
    _that(str(document.get("openapi")).startswith("3.1"), "it is not OpenAPI 3.1")
    urls = [str(entry.get("url")) for entry in document.get("servers") or [{}]]
    for url in urls:
        base = "http://h/p/api/v1/openapi.json"
        there = urljoin(base, url).rstrip("/") == "http://h/p/api/v1"
        _that(there, f"its server {url!r} does not lead to /api/v1 behind a prefix")
    repeated = [path for path in document["paths"] if path.startswith("/api/v1")]
    _that(not repeated, f"its paths repeat /api/v1: {repeated[:3]}")


async def _server_document(suite: _Suite) -> None:
    """AGI-6.7: ``nogat-server/1``, one entry for the server itself."""
    answer = await suite.front("GET", "/api/v1/server")
    _that(answer.status == 200, f"GET /api/v1/server answers {answer.status}")
    document = _json(answer, "GET /api/v1/server")
    schema = files("tuga") / "schemas" / "nogat" / "server-1.schema.json"
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    wrong = [f"{e.json_path}: {e.message}" for e in validator.iter_errors(document)]
    _that(not wrong, f"it is no nogat-server/1: {'; '.join(wrong[:3])}")
    _that(len(document["services"]) == 1, "it has more than the server's own entry")
    for major, base in document["services"][0]["api"].items():
        there = urljoin("http://h/p/api/v1/server", base).rstrip("/")
        leads = there == f"http://h/p/api/v{major}"
        _that(leads, f"its api {base!r} does not lead to /api/v{major} behind a prefix")


async def _server_names_no_gui(suite: _Suite) -> None:
    """AGI-6.7: only a front names a GUI, its regulamin and a state."""
    document = _json(await suite.front("GET", "/api/v1/server"), "/api/v1/server")
    named = {"gui", "terms", "state"} & set(document["services"][0])
    _that(not named, f"the server's entry names {', '.join(sorted(named))}")


async def _page_routes(suite: _Suite) -> None:
    """DEV-15.22: no route of a page is under ``/api/v1/``."""
    for method, path in _PAGE_ONLY:
        answer = await suite.front(method, path)
        _that(answer.status == 404, f"{method} {path} answers {answer.status}")


async def _unknown_path(suite: _Suite) -> None:
    """AGI-6.3, AGI-6.4: a problem document in the client's language."""
    path = "/api/v1/no-such-route"
    for asked, language in ((None, "en"), ("pl", "pl"), ("de", "en")):
        headers = {"Accept-Language": asked} if asked else {}
        answer = await suite.front("GET", path, headers=headers)
        what = f"GET {path}"
        body = _problem(answer, 404, "not_found", what)
        got = answer.header("content-language")
        _that(got == language, f"{what} for {asked} is in {got}, not {language}")
        title = registry()["not_found"][f"title_{language}"]
        _that(body["title"] == title, f"its title for {asked} is {body['title']!r}")


async def _health(suite: _Suite) -> None:
    """AGI-6.11: open to all, never stored, with the server's version."""
    known = await _version(suite)
    apps = {"a": suite.server.app, "no": suite.server.local}
    for keys, app in apps.items():
        if app is None:
            continue
        for method in ("GET", "HEAD"):
            answer = await suite.ask(method, "/health", app=app)
            what = f"{method} /health without a key of the app with {keys} key file"
            _that(answer.status == 200, f"{what} answers {answer.status}")
            stored = answer.header("cache-control")
            _that(stored == "no-store", f"{what} has Cache-Control {stored}")
            if method == "GET":
                body = _json(answer, what)
                _that(body.get("status") == "ok", f"its status is {body.get('status')}")
                _of_version(body, known, what)


async def _version(suite: _Suite) -> str:
    """Return the version the server's own entry names."""
    entry = _json(await suite.front("GET", "/api/v1/server"), "/api/v1/server")
    return str(entry["services"][0]["version"])


def _of_version(body: Mapping[str, Any], known: str, what: str) -> None:
    told = body.get("version")
    _that(told == known, f"{what} has the version {told!r}, not {known!r} of its entry")


async def _health_failed(suite: _Suite) -> None:
    """AGI-6.11: ``503`` and a reason while a dependency of the server fails."""
    if suite.server.failing is None:
        raise _Skipped("the server owns no dependency that can fail (`failing`)")
    known = await _version(suite)
    for method in ("HEAD", "GET"):
        answer = await suite.ask(method, "/health", app=suite.server.failing)
        _that(answer.status == 503, f"{method} /health answers {answer.status}")
        stored = answer.header("cache-control") != "no-store"
        _that(not stored, f"{method} /health may be stored")
    body = _json(answer, "/health")
    _of_version(body, known, "a failed /health")
    _that(body.get("status") == "failed", f"its status is {body.get('status')}")
    reason = body.get("reason")
    named = isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]*", reason)
    _that(named, f"its reason {reason!r} is no snake_case code")


async def _key_missing(suite: _Suite) -> None:
    """AGI-6.13: every path but ``/health`` needs a client's key."""
    paths = ["/", "/api/v1/server", "/api/v1/openapi.json", "/api/admin/", "/healthy"]
    for path in [*paths, *([suite.server.ogcapi] if suite.server.ogcapi else [])]:
        answer = await suite.ask("GET", path)
        what = f"GET {path} without a key"
        _problem(answer, 401, "unauthorized", what, "front_key_missing")
        asked = answer.header("www-authenticate")
        _that(asked == "Bearer", f"{what} has WWW-Authenticate {asked}")
    run_key = {"X-API-Key": suite.server.run_key or _WRONG}
    answer = await suite.ask("GET", "/api/v1/server", headers=run_key)
    _that(answer.status == 401, f"the run key opens it with {answer.status}")


async def _key_wrong(suite: _Suite) -> None:
    """AGI-6.13: a key the file does not hold."""
    first = suite.server.keys[0]
    for key in (_WRONG, first[:-1], first.upper(), f"{first}{first}"):
        if key == first:  # a key of digits only has no upper case
            continue
        answer = await suite.ask("GET", "/api/v1/server", key=key)
        _problem(answer, 401, "unauthorized", "a wrong key", "front_key_invalid")


async def _key_rotation(suite: _Suite) -> None:
    """AGI-6.13: both keys of a client open the server."""
    for place, key in zip(("first", "second"), suite.server.keys, strict=True):
        answer = await suite.ask("GET", "/api/v1/server", key=key)
        _that(answer.status == 200, f"the {place} key answers {answer.status}")


async def _keyed_run_front(suite: _Suite) -> None:
    """AGI-6.8, AGI-6.13: a client's key starts no keyed run."""
    run_key = {"X-API-Key": suite.server.run_key or _WRONG}
    for method, path in _keyed(suite):
        for headers in ({}, run_key):
            answer = await suite.front(method, path, headers=headers)
            what = f"{method} {path} with a client's key"
            _problem(answer, 403, "forbidden", what, "public_read_only")


async def _keyed_run_local(suite: _Suite) -> None:
    """AGI-6.8: without a key file a keyed run needs the server's key."""
    for method, path in _keyed(suite):
        for headers in ({}, {"X-API-Key": _WRONG}):
            answer = await suite.ask(method, path, app=suite.local, headers=headers)
            what = f"{method} {path} {'with a wrong' if headers else 'without a'} key"
            _problem(answer, 401, "unauthorized", what)


async def _keyed_run_head(suite: _Suite) -> None:
    """AGI-6.8: a server runs a ``HEAD`` as its ``GET``."""
    paths = [path for method, path in _keyed(suite) if method == "GET"]
    if not paths:
        raise _Skipped("no keyed route is a GET")
    for path in paths:
        answer = await suite.front("HEAD", path)
        _that(answer.status == 403, f"HEAD {path} answers a client {answer.status}")
        if suite.server.local is not None:
            answer = await suite.ask("HEAD", path, app=suite.server.local)
            _that(answer.status == 401, f"HEAD {path} answers {answer.status}")


async def _keyed_run_other_path(suite: _Suite) -> None:
    """AGI-6.8: no other writing of a keyed path runs it, a control character's first.

    A router whose routes end in ``$`` takes ``/run%0A`` for ``/run``.
    """
    apps: list[tuple[ASGIApp, str | None]] = [(suite.server.app, suite.server.keys[0])]
    if suite.server.local is not None:
        apps.append((suite.server.local, None))
    for method, path in _keyed(suite):
        last = path.rindex("/")
        written = [f"{path}{end}" for end in ("%0A", "%0D", "%00", "%7F", "/", "%20")]
        written += [f"/{path}", f"{path[:last]}/{path[last:]}"]
        written += [f"{path[:last]}%2F{path[last + 1 :]}"]
        for other in written:
            for app, key in apps:
                for way in {method, "HEAD"} if method == "GET" else {method}:
                    answer = await suite.ask(way, other, app=app, key=key)
                    _that(
                        answer.status in _REFUSED,
                        f"{way} {other} reaches the run: it answers {answer.status}",
                    )


def _keyed(suite: _Suite) -> tuple[Route, ...]:
    if not suite.keyed:
        raise _Skipped("the server has no route whose rest.key is true")
    return suite.keyed


async def _keyed_job(suite: _Suite) -> None:
    """AGI-6.10: a job of a keyed command has that command's access."""
    body = suite.server.keyed_job
    if body is None:
        raise _Skipped("the server runs no keyed command as a job (`keyed_job`)")
    answer = await suite.front("POST", "/api/v1/jobs", body=body)
    _problem(answer, 403, "forbidden", "a client's keyed job", "public_read_only")
    if suite.server.local is not None:
        answer = await suite.ask(
            "POST", "/api/v1/jobs", app=suite.server.local, body=body
        )
        _problem(answer, 401, "unauthorized", "a keyed job without the key")


async def _job_limit(suite: _Suite) -> None:
    """AGI-6.10: a client's active jobs."""
    body, limit = suite.server.job, suite.server.job_limit
    if body is None:
        raise _Skipped("the server runs no job (`job`)")
    started = []
    try:
        for number in range(1, limit + 1):
            answer = await suite.front("POST", "/api/v1/jobs", body=body)
            _that(answer.status == 202, f"job {number} answers {answer.status}")
            started.append(answer.header("location") or "")
            relative = re.fullmatch(r"jobs/[^/]+", started[-1])
            _that(relative, f"its Location {started[-1]!r} is not jobs/<id>")
        answer = await suite.front("POST", "/api/v1/jobs", body=body)
        what = f"job {limit + 1} of a client"
        _problem(answer, 429, "rate_limited", what, "job_limit")
    finally:
        for place in started:
            if place:
                await suite.front("POST", f"/api/v1/{place}/cancel")


async def _forwarded_host(suite: _Suite) -> None:
    """AGI-6.9: a link names ``Host``, never ``X-Forwarded-Host``."""
    forged = {"X-Forwarded-Host": _EVIL, "Forwarded": f"host={_EVIL}"}
    answer = await suite.front("GET", _ogcapi(suite), headers=forged)
    links = _links(answer)
    _that(links, "the document holds no absolute link of this server")
    _that(_EVIL.encode() not in answer.body, "it names the host a request forged")


async def _forwarded_prefix(suite: _Suite) -> None:
    """AGI-6.9: a link has the scheme and prefix of a front, of nobody else."""
    sent = {"X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/suite-prefix"}
    path = _ogcapi(suite)
    wanted = f"https://{_HOST}/suite-prefix/"
    links = _links(await suite.front("GET", path, headers=sent))
    _that(links, "the document holds no absolute link of this server")
    wrong = [link for link in links if not link.startswith(wanted)]
    _that(not wrong, f"a link of a front's request is {wrong[:1]}, not {wanted}…")
    if suite.server.local is None:
        return
    answer = await suite.ask("GET", path, app=suite.server.local, headers=sent)
    wrong = [link for link in _links(answer) if link.startswith("https:")]
    _that(b"suite-prefix" not in answer.body and not wrong, "any client sets them")


def _ogcapi(suite: _Suite) -> str:
    if suite.server.ogcapi is None:
        raise _Skipped("the server has no OGC API (`ogcapi`)")
    return suite.server.ogcapi


def _links(answer: Answer) -> list[str]:
    """Return every absolute link of a JSON document that names this server."""
    _that(answer.status == 200, f"the OGC API document answers {answer.status}")
    found: list[str] = []
    left = [_json(answer, "the OGC API document")]
    while left:
        value = left.pop()
        if isinstance(value, dict):
            left.extend(value.values())
        elif isinstance(value, list):
            left.extend(value)
        elif isinstance(value, str) and urlsplit(value).netloc in (
            _HOST,
            _LOCAL,
            _EVIL,
        ):
            found.append(value)
    return found


async def _foreign_host(suite: _Suite) -> None:
    """AGI-6.9: a name that a page pointed at this computer is not the server's."""
    for name in (_EVIL, f"{_EVIL}:8070", f"localhost.{_EVIL}"):
        headers = {"Host": name}
        answer = await suite.ask(
            "GET", "/api/v1/server", app=suite.local, headers=headers
        )
        _problem(answer, 403, "forbidden", f"the host {name}", "invalid_host")


async def _cross_site_write(suite: _Suite) -> None:
    """AGI-6.9: a page of another site writes nothing; no browser passes."""
    path = "/api/v1/no-such-route"  # refused before a route is looked for
    own = await suite.ask("POST", path, app=suite.local)
    _that(own.status == 404, f"POST {path} of no browser answers {own.status}")
    for headers in (
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site", "Origin": f"https://{_EVIL}"},
        {"Origin": f"http://{_EVIL}:8070"},
        {"Origin": "null"},
    ):
        answer = await suite.ask("POST", path, app=suite.local, headers=headers)
        _problem(answer, 403, "forbidden", f"POST with {headers}", "cross_site")


async def _content_type(suite: _Suite) -> None:
    """AGI-6.9: a body a page can send without asking first is not read."""
    for kind in ("text/plain", "text/plain; x=application/json", None):
        answer = await suite.front(
            "POST",
            "/api/v1/no-such-route",
            headers={"Content-Type": kind} if kind else {},
            content=b"{}",
        )
        what = f"a POST of {kind or 'no type'}"
        _problem(answer, 400, "validation_error", what, "content_type")


async def _request_limit(suite: _Suite) -> None:
    """AGI-6.9: a client is its key, whatever address it says it has."""
    before = suite.sent  # both keys are one client's, whose limit the cases above used
    await _limited(suite, "a client", before, key=suite.server.keys[1])


async def _forwarded_for(suite: _Suite) -> None:
    """AGI-6.9: a forged address gives nobody another limit."""
    await _limited(suite, "an address", 0, app=suite.local, peer="203.0.113.5")


async def _limited(suite: _Suite, who: str, before: int, **asked: Any) -> None:
    """Send requests until one is refused: not above the limit, and not under it.

    `before` is how many the client may have had counted, of which some were refused
    uncounted: a limit that is lower than the server's by more than those is found.
    """
    limit = suite.server.request_limit
    for number in range(limit + 1):
        forged = {"X-Forwarded-For": f"192.0.2.{number % 250 + 1}"}
        path = "/api/v1/server"
        answer = await suite.ask("GET", path, headers=forged, **asked)
        if answer.status == 429:
            _problem(answer, 429, "rate_limited", "a request over the limit")
            wait = answer.header("retry-after") or ""
            _that(wait.isdecimal() and int(wait) > 0, f"its Retry-After is {wait!r}")
            most = before + number
            _that(most >= limit, f"{who} is refused after {most} requests, not {limit}")
            return
    raise _Failed(f"{who} sent {limit + 1} requests unlimited")


async def _health_unlimited(suite: _Suite) -> None:
    """AGI-6.11: a monitor is never refused."""
    for _ in range(suite.server.request_limit + 1):
        answer = await suite.ask("GET", "/health", peer="203.0.113.6")
        _that(answer.status == 200, f"/health answers {answer.status} in the end")


async def _no_key_in_logs(suite: _Suite) -> None:
    """AGI-6.13, DEV-12.5: what the cases above left in the logs."""
    keys = [*suite.server.keys, _WRONG]
    if suite.server.run_key is not None:
        keys.append(suite.server.run_key)
    for text in suite.records.texts:
        _that(not any(key in text for key in keys), "a log record holds a key")
    if suite.server.logs is not None:
        for path in suite.server.logs.rglob("*"):
            if path.is_file():
                held = path.read_bytes()
                found = any(key.encode() in held for key in keys)
                _that(not found, f"the log {path.name} holds a key")


# the limits come after what needs requests, the logs after everything
_CASES: Final[dict[str, Case]] = {
    "openapi": _openapi,
    "server_document": _server_document,
    "server_names_no_gui": _server_names_no_gui,
    "page_routes": _page_routes,
    "unknown_path": _unknown_path,
    "health": _health,
    "health_failed": _health_failed,
    "key_missing": _key_missing,
    "key_wrong": _key_wrong,
    "key_rotation": _key_rotation,
    "keyed_run_front": _keyed_run_front,
    "keyed_run_local": _keyed_run_local,
    "keyed_run_head": _keyed_run_head,
    "keyed_run_other_path": _keyed_run_other_path,
    "keyed_job": _keyed_job,
    "job_limit": _job_limit,
    "forwarded_host": _forwarded_host,
    "forwarded_prefix": _forwarded_prefix,
    "foreign_host": _foreign_host,
    "cross_site_write": _cross_site_write,
    "content_type": _content_type,
    "request_limit": _request_limit,
    "forwarded_for": _forwarded_for,
    "health_unlimited": _health_unlimited,
    "no_key_in_logs": _no_key_in_logs,
}

CASES: Final = tuple(_CASES)
"""The names of the cases, in the order they run."""
