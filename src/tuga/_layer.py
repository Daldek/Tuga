"""The layer around a server's ASGI app: who calls, what it may do and how often."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from tuga._keys import Client, ClientKeys
from tuga._limits import JobLimiter, JobSlot, RateLimiter
from tuga._problems import Message, Problem, Receive, Scope, Send, header, problem

__all__ = ["Caller", "Layer", "caller"]

ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]
_SCOPE: Final = "tuga.caller"
_POLICY_VIOLATION: Final = 1008  # RFC 6455 7.4.1


@dataclass(frozen=True)
class Caller:
    """Who sent a request the layer let through.

    Attributes
    ----------
    client : Client
        The client: the name of its key, or without a key file its address.
    """

    client: Client
    _layer: Layer = field(repr=False)

    def run_refused(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why this client may not start a keyed run; None when it may.

        For a run the layer cannot tell by its method and path: a job, whose command
        is in the body, or a route that also answers a plan (``?check=true``). The
        server sends the answer instead of running.
        """
        return self._layer._run_refused(scope)

    def start_job(self) -> JobSlot | None:
        """Take a place for a job; None when the client has its most active jobs.

        The server gives the place back with `JobSlot.release` when the job ended,
        however it ended, and answers None with `job_limit_reached`.
        """
        return self._layer._jobs.start(self.client)

    def job_limit_reached(self, scope: Mapping[str, Any]) -> Problem:
        """Return the answer to a job over the limit (``429``, ``job_limit``)."""
        limit = self._layer._jobs.limit
        return problem(
            scope,
            "rate_limited",
            f"The client already has {limit} active job(s) on this server",
            reason="job_limit",
            details={"limit": limit},
            hint="Wait for one of them to end or cancel one.",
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


class Layer:
    """ASGI middleware that every server of the ecosystem puts around its app.

    With a key file every request but ``/health`` carries a client's key, and that
    client may do what the public may: a keyed run is refused. Without one a keyed run
    needs the server's own key in ``X-API-Key``. No path is outside the check.

    The app never sees a key: the layer drops the header it checked.

    Parameters
    ----------
    app : ASGI application
        The server's app.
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
    job_limit : int, optional
        Active jobs of one client.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        clients: ClientKeys | None = None,
        run_key: str | None = None,
        is_keyed_run: Callable[[str, str], bool] = lambda method, path: False,
        request_limit: int = 300,
        request_window: float = 60,
        job_limit: int = 2,
    ) -> None:
        self.app = app
        self._clients = clients
        self._run_key = run_key.encode() if run_key else None
        self._is_keyed_run = is_keyed_run
        self._rate = RateLimiter(request_limit, request_window)
        self._jobs = JobLimiter(job_limit)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a request on to the app or answer it with a problem."""
        if scope["type"] == "lifespan" or _is_health(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] not in ("http", "websocket"):
            raise ValueError(f"the layer cannot check a {scope['type']!r} connection")
        checked = self._check(scope)
        if not isinstance(checked, Problem):
            await self.app(checked, receive, send)
        elif scope["type"] == "http":
            await checked(scope, receive, send)
        else:  # closed before it is accepted, a WebSocket answers 403
            close: Message = {"type": "websocket.close", "code": _POLICY_VIOLATION}
            await send(close)

    def _check(self, scope: Scope) -> Scope | Problem:
        """Return the scope for the app, or the problem that refuses the request."""
        client = self._client(scope)
        if isinstance(client, Problem):
            return client
        wait = self._rate.wait(client)
        if wait:
            return problem(
                scope,
                "rate_limited",
                f"More than {self._rate.limit} requests in {self._rate.window:g} s",
                reason="request_limit",
                details={"retry_after_s": wait},
                headers={"Retry-After": str(wait)},
            )
        dropped = {b"authorization"} if self._clients is not None else set()
        if self._is_keyed_run(_method(scope), _path(scope)):
            refusal = self._run_refused(scope)
            if refusal is not None:
                return refusal
            dropped.add(b"x-api-key")
        headers = [(n, v) for n, v in scope.get("headers", []) if n not in dropped]
        return {**scope, "headers": headers, _SCOPE: Caller(client, self)}

    def _client(self, scope: Scope) -> Client | Problem:
        if self._clients is None:
            address = scope.get("client")
            return Client(str(address[0]) if address else "unknown")
        values = header(scope, b"authorization")
        scheme, _, key = (values[0] if len(values) == 1 else "").partition(" ")
        if not values:
            reason, message = "front_key_missing", "The request carries no client key"
        elif scheme.lower() != "bearer" or not key.strip():
            reason, message = "front_key_invalid", "The request carries no Bearer key"
        else:
            client = self._clients.client_of(key.strip())
            if client is not None:
                return client
            reason, message = "front_key_invalid", "The client key is not known here"
        return problem(
            scope,
            "unauthorized",
            message,
            reason=reason,
            hint="Send the client's key as Authorization: Bearer <key>.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    def _run_refused(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why a keyed run is refused; None when the server's key is right."""
        if self._clients is not None:
            return problem(
                scope,
                "forbidden",
                "This server serves a front: it runs nothing that needs its own key",
                reason="public_read_only",
            )
        if self._run_key is None:
            reason, message = "api_key_not_configured", "The server has no run key"
        else:
            values = header(scope, b"x-api-key")
            if len(values) == 1 and hmac.compare_digest(
                values[0].encode("latin-1"), self._run_key
            ):
                return None
            reason, message = (
                ("api_key_invalid", "The server's key is not the one sent")
                if values
                else ("api_key_missing", "The request carries no server's key")
            )
        return problem(
            scope,
            "unauthorized",
            message,
            reason=reason,
            hint="Send the server's key in the X-API-Key header.",
        )


def _is_health(scope: Mapping[str, Any]) -> bool:
    """Whether a request asks for the server's state, open to all (AGI-6.11)."""
    asked = scope["type"] == "http" and scope.get("method") in ("GET", "HEAD")
    return asked and _path(scope) == "/health"


def _method(scope: Mapping[str, Any]) -> str:
    """Return the method a route is known by: a server runs a `HEAD` as its `GET`."""
    method = str(scope.get("method", "GET"))  # a WebSocket is opened with a GET
    return "GET" if method == "HEAD" else method


def _path(scope: Mapping[str, Any]) -> str:
    """Return the request's path below the prefix the app is mounted under."""
    path, root = str(scope.get("path", "")), str(scope.get("root_path", ""))
    if root and (path == root or path.startswith(f"{root}/")):
        path = path[len(root) :]
    return path or "/"
