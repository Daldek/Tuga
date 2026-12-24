"""The layer around a server's ASGI app: who calls, what it may do and how often."""

from __future__ import annotations

import hmac
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from tuga._asgi import (
    ASGIApp,
    Message,
    Receive,
    Scope,
    Send,
    answer,
    header,
    host,
    path_of,
    url_path,
)
from tuga._guard import Guard
from tuga._keys import Client, ClientKeys
from tuga._limits import JobLimiter, JobSlot, RateLimiter
from tuga._problems import Problem, problem
from tuga._proxy import (
    TrustedProxies,
    counted_as,
    forwarded_prefix,
    forwarded_scheme,
    peer_of,
)
from tuga._server import (
    Check,
    Checks,
    Health,
    Service,
    health_answer,
    server_document,
)

__all__ = ["Caller", "Layer", "absolute_link", "caller"]

_SCOPE: Final = "tuga.caller"
_POLICY_VIOLATION: Final = 1008  # RFC 6455 7.4.1
_READ: Final = ("GET", "HEAD")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_NO_KEY: Final = {
    "en": "The request carries no client key",
    "pl": "Żądanie nie zawiera klucza klienta",
}
_NO_BEARER: Final = {
    "en": "The request carries no Bearer key",
    "pl": "Żądanie nie zawiera klucza typu Bearer",
}
_UNKNOWN_KEY: Final = {
    "en": "The client key is not known here",
    "pl": "Serwer nie zna tego klucza klienta",
}
_NO_RUN_KEY: Final = {
    "en": "The server has no run key",
    "pl": "Serwer nie ma ustawionego klucza uruchomień",
}
_WRONG_RUN_KEY: Final = {
    "en": "The server's key is not the one sent",
    "pl": "Wysłany klucz nie jest kluczem serwera",
}
_RUN_KEY_MISSING: Final = {
    "en": "The request carries no server's key",
    "pl": "Żądanie nie zawiera klucza serwera",
}


@dataclass(frozen=True)
class Caller:
    """Who sent a request the layer let through.

    Attributes
    ----------
    client : Client
        The client: the name of its key, or without a key file its IPv4 address or
        its IPv6 /64 network, which no log holds (DEV-12.5).
    """

    client: Client
    _layer: Layer = field(repr=False)
    _base: str = ""  # the path of the app's root at the address the client used
    _run_checked: bool = False  # the layer saw the right run key, and dropped it

    def run_refused(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why this client may not start a keyed run; None when it may.

        For a run the layer cannot tell by its method and path: a job, whose command
        is in the body, or a route that also answers a plan (``?check=true``). The
        server sends the answer instead of running.
        """
        return None if self._run_checked else self._layer._run_refused(scope)

    def start_job(self) -> JobSlot | None:
        """Take a place for a job; None when the client has its most active jobs.

        The server starts the job in a ``with`` of the place, which gives it back when
        that fails; once started, the job keeps it (`JobSlot.keep`) and gives it back
        with `JobSlot.release`, however it ended. It answers None with
        `job_limit_reached`.
        """
        return self._layer._jobs.start(self.client)

    def job_limit_reached(self, scope: Mapping[str, Any]) -> Problem:
        """Return the answer to a job over the limit (``429``, ``job_limit``)."""
        limit = self._layer._jobs.limit
        return problem(
            scope,
            "rate_limited",
            {
                "en": f"The client already has {limit} active job(s) on this server",
                "pl": f"Aktywne zadania klienta na tym serwerze: {limit}, więcej nie "
                "może mieć",
            },
            reason="job_limit",
            details={"limit": limit},
            hint={
                "en": "Wait for one of them to end or cancel one.",
                "pl": "Poczekaj, aż któreś się skończy, albo anuluj je.",
            },
        )


def caller(scope: Mapping[str, Any]) -> Caller:
    """Return who sent a request, from the scope the layer passed to the app.

    Raises
    ------
    LookupError
        When the request did not come through the layer.
    """
    found = scope.get(_SCOPE)
    if not isinstance(found, Caller):
        raise LookupError("the request did not come through tuga.Layer")
    return found


def absolute_link(scope: Mapping[str, Any], path: str) -> str:
    """Return an absolute link to a path of the server, for OGC API only (AGI-6.9).

    It names the address the client used: the request's ``Host``, its scheme and the
    prefix a front or a trusted proxy sent. Every other link and ``Location`` stays
    relative.

    Parameters
    ----------
    scope : Mapping
        The scope the layer passed to the app.
    path : str
        The path below the server's root, as a URL writes it, with its query.

    Raises
    ------
    LookupError
        When the request did not come through the layer.
    """
    base = caller(scope)._base
    if not path.startswith("/"):
        raise ValueError("the path of a link starts with /")
    asked = host(scope)
    if asked is not None:
        name = asked[0]
    else:  # HTTP/1.0 without Host, or one that names no host
        address, port = scope.get("server") or ("", None)
        if port is None:  # a Unix socket has a path, if anything
            name = "localhost"
        else:
            name = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
    return f"{scope.get('scheme', 'http')}://{name}{base}{path}"


class Layer:
    """ASGI middleware that every server of the ecosystem puts around its app.

    It answers ``/health`` and ``/api/v1/server`` itself.

    With a key file every request but ``/health`` carries a client's key, and that
    client may do what the public may: a keyed run is refused. Without one a keyed run
    needs the server's own key in ``X-API-Key``. No path is outside the check, and one
    with a control character is no path here (``404``): a router may take it for the
    route without it.

    The app never sees a client's key, nor a run key the layer checked or, with a key
    file, any. The layer drops every header of a proxy too, but the
    ``X-Forwarded-Proto`` and ``X-Forwarded-Prefix`` it believed; the scope's
    ``client`` and ``scheme`` are then the client's.

    Parameters
    ----------
    app : ASGI application
        The server's app.
    service : Service
        The server itself: its tool, its version and what it serves.
    clients : ClientKeys, optional
        The clients' keys, from `client_keys`; None serves without a front.
    run_key : str, optional
        The server's run key, from ``credential(tool, "api")``.
    is_keyed_run : callable, optional
        Given a request's method and path below the app's prefix, whether it is a run
        whose ``rest.key`` is true (AGI-6.8), for every path the server answers it
        at; by default no request is. A ``HEAD`` is asked about as the ``GET`` it
        stands for. A run known only by its body or query is the server's to check
        with `Caller.run_refused`.
    request_limit, request_window : int, float, optional
        Requests of one client in so many seconds.
    is_limited : callable, optional
        Whether a request counts under ``request_limit``, from its method and its path;
        by default each does. A server with a page of many files leaves those out.
    job_limit : int, optional
        Active jobs of one client.
    trusted_proxies : str or iterable of str, optional
        Addresses, networks or ``unix``: the peers whose ``X-Forwarded-For`` and
        ``X-Forwarded-Proto`` are believed. With a key file the client's key takes
        their place, and no address is read.
    proxy_prefix : bool, optional
        Whether the trusted proxy sets ``X-Forwarded-Prefix`` itself; by default the
        header is ignored, since a proxy that does not know it passes a visitor's on.
        With a key file the header is a known client's and is read without this.
    hosts : iterable of str, optional
        The names the server answers for beside ``localhost`` and the loopback
        addresses, or the addresses of its pages, such as those of ``[nogat] gui``.
        Another ``Host`` is refused (``403``, ``invalid_host``), and so is a write that
        a page of another site sends (``cross_site``). A client's key takes their
        place, since no page has one, and ``/health`` answers for any name.
    content_types : iterable of str, optional
        The types of a ``POST``'s body the server takes.
    checks : Mapping, optional
        The dependencies the server owns, its database or its store: the ``reason`` of
        a failure and a check that is true while the dependency works, a coroutine
        function if it waits; another runs in a thread. Requests for ``/health`` share
        one run, whose result is kept for a second.
    front_health : callable, optional
        A front's: given the name of the host asked for, in lower case and empty
        without one, its state from the last refresh. ``/api/v1/server`` is then the
        app's to answer, with `server_document`.

    Raises
    ------
    TugaError
        When a trusted proxy is no address and no network, or a host is no name.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        service: Service,
        clients: ClientKeys | None = None,
        run_key: str | None = None,
        is_keyed_run: Callable[[str, str], bool] = lambda method, path: False,
        request_limit: int = 300,
        request_window: float = 60,
        is_limited: Callable[[str, str], bool] = lambda method, path: True,
        job_limit: int = 2,
        trusted_proxies: str | Iterable[str] = "127.0.0.1",
        proxy_prefix: bool = False,
        hosts: Iterable[str] = (),
        content_types: Iterable[str] = ("application/json",),
        checks: Mapping[str, Check] | None = None,
        front_health: Callable[[str], Health] | None = None,
    ) -> None:
        self.app = app
        self._clients = clients
        self._run_key = run_key.encode() if run_key else None
        self._is_keyed_run = is_keyed_run
        self._rate = RateLimiter(request_limit, request_window)
        self._is_limited = is_limited
        self._jobs = JobLimiter(job_limit)
        self._proxies = TrustedProxies(trusted_proxies)
        self._prefixed = proxy_prefix or clients is not None
        self._guard = Guard(hosts, content_types)
        self._service = service
        self._checks = Checks(checks or {})
        self._front_health = front_health
        document = server_document([service])
        self._document = json.dumps(document, ensure_ascii=False).encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a request on to the app or answer it."""
        kind = scope["type"]
        if kind == "lifespan":
            await self.app(scope, receive, send)
            return
        if kind not in ("http", "websocket"):
            raise ValueError(f"the layer cannot check a {kind!r} connection")
        path = path_of(scope)
        if kind == "http" and path == "/health":
            await self._answer_health(scope, receive, send)
            return
        passed = self._check(scope, path) if _is_plain(scope) else _no_route(scope)
        if isinstance(passed, Problem):
            if kind == "http":
                await passed(scope, receive, send)
            else:  # closed before it is accepted, a WebSocket answers 403
                close: Message = {"type": "websocket.close", "code": _POLICY_VIOLATION}
                await send(close)
        elif self._describes(scope, path):
            headers = {
                "Content-Type": "application/json",
                "Content-Language": "en",
                "Cache-Control": "no-cache",
            }
            await answer(scope, send, 200, headers, self._document)
        else:
            await self.app(passed, receive, send)

    async def _answer_health(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer ``/health``: open to all, never limited (AGI-6.11)."""
        if scope["method"] not in _READ:
            refused = problem(
                scope,
                "method_not_allowed",
                {
                    "en": "/health is only read",
                    "pl": "Adres /health można tylko odczytać",
                },
                reason="health_is_read",
                headers={"Allow": ", ".join(_READ)},
            )
            await refused(scope, receive, send)
            return
        if self._front_health is not None:
            asked = host(scope)
            health = self._front_health(asked[1] if asked else "")
        else:
            health = await self._checks.state()
        await answer(scope, send, *health_answer(self._service, health))

    def _describes(self, scope: Scope, path: str) -> bool:
        """Whether the layer answers a request with the server's own document."""
        return (
            self._front_health is None
            and path == "/api/v1/server"
            and scope["type"] == "http"
            and scope["method"] in _READ
        )

    def _check(self, scope: Scope, path: str) -> Scope | Problem:
        """Return the scope for the app, or the problem that refuses the request."""
        passed = dict(scope)
        if self._clients is None:
            foreign = self._guard.foreign(scope)
            if foreign is not None:
                return foreign
            peer = peer_of(scope)
            believed = self._proxies.trusts(peer)
            address = self._proxies.client(peer, scope)
            client = Client(counted_as(address))
            if address != peer:
                passed["client"] = (str(address), 0)
        else:
            found = self._client(self._clients, scope)
            if isinstance(found, Problem):
                return found
            client, believed = found, True
        unread = self._guard.unread(scope)
        if unread is not None:
            return unread
        method = _method(scope)
        wait = self._rate.wait(client) if self._is_limited(method, path) else 0
        if wait:
            limit, window = self._rate.limit, f"{self._rate.window:g}"
            return problem(
                scope,
                "rate_limited",
                {
                    "en": f"More than {limit} requests in {window} s",
                    "pl": f"Więcej niż {limit} żądań w ciągu {window} s",
                },
                reason="request_limit",
                details={"retry_after_s": wait},
                headers={"Retry-After": str(wait)},
            )
        front = self._clients is not None
        dropped = {b"authorization", b"x-api-key"} if front else set()
        run_checked = self._is_keyed_run(method, path)
        if run_checked:
            refusal = self._run_refused(scope)
            if refusal is not None:
                return refusal
            dropped.add(b"x-api-key")
        scheme = forwarded_scheme(scope) if believed else None
        prefix = forwarded_prefix(scope) if believed and self._prefixed else None
        kept = set()
        if scheme is not None:
            passed["scheme"] = scheme
            kept.add(b"x-forwarded-proto")
        if prefix is not None:
            kept.add(b"x-forwarded-prefix")
        passed["headers"] = [
            (name, value)
            for name, value in scope.get("headers", [])
            if name not in dropped and (name in kept or not _of_a_proxy(name))
        ]
        base = (prefix or "") + url_path(str(scope.get("root_path", "")))
        passed[_SCOPE] = Caller(client, self, base, run_checked)
        return passed

    @staticmethod
    def _client(clients: ClientKeys, scope: Scope) -> Client | Problem:
        """Return the client whose key a request carries, or its refusal."""
        values = header(scope, b"authorization")
        scheme, _, key = (values[0] if len(values) == 1 else "").partition(" ")
        if not values:
            reason, message = "front_key_missing", _NO_KEY
        elif scheme.lower() != "bearer" or not key.strip():
            reason, message = "front_key_invalid", _NO_BEARER
        else:
            client = clients.client_of(key.strip())
            if client is not None:
                return client
            reason, message = "front_key_invalid", _UNKNOWN_KEY
        return problem(
            scope,
            "unauthorized",
            message,
            reason=reason,
            hint={
                "en": "Send the client's key as Authorization: Bearer <key>.",
                "pl": "Wyślij klucz klienta jako Authorization: Bearer <klucz>.",
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    def _run_refused(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why a keyed run is refused; None when the server's key is right."""
        if self._clients is not None:
            return problem(
                scope,
                "forbidden",
                {
                    "en": "This server serves a front: it runs nothing that needs its "
                    "own key",
                    "pl": "Ten serwer obsługuje front: nie uruchamia niczego, co "
                    "wymaga jego własnego klucza",
                },
                reason="public_read_only",
            )
        if self._run_key is None:
            reason, message = "api_key_not_configured", _NO_RUN_KEY
        else:
            values = header(scope, b"x-api-key")
            if len(values) == 1 and hmac.compare_digest(
                values[0].encode("latin-1"), self._run_key
            ):
                return None
            reason, message = (
                ("api_key_invalid", _WRONG_RUN_KEY)
                if values
                else ("api_key_missing", _RUN_KEY_MISSING)
            )
        return problem(
            scope,
            "unauthorized",
            message,
            reason=reason,
            hint={
                "en": "Send the server's key in the X-API-Key header.",
                "pl": "Wyślij klucz serwera w nagłówku X-API-Key.",
            },
        )


def _is_plain(scope: Mapping[str, Any]) -> bool:
    return _CONTROL.search(str(scope.get("path", ""))) is None


def _no_route(scope: Mapping[str, Any]) -> Problem:
    return problem(
        scope,
        "not_found",
        {
            "en": "No path of this server holds a control character",
            "pl": "Żaden adres tego serwera nie zawiera znaku sterującego",
        },
        reason="unknown_route",
    )


def _method(scope: Mapping[str, Any]) -> str:
    """Return the method a route is known by: a server runs a `HEAD` as its `GET`."""
    method = str(scope.get("method", "GET"))  # a WebSocket is opened with a GET
    return "GET" if method == "HEAD" else method


def _of_a_proxy(name: bytes) -> bool:
    return name.startswith(b"x-forwarded-") or name in (b"forwarded", b"x-real-ip")
