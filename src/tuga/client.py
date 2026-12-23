"""The client of a computation: a tool or a front calls a service (Nogat AGI-6.13).

`connect` finds the service in the one address table of a deployment, reads the
caller's key to it and returns a `ServiceClient`. A service that does not answer raises
`SourceUnavailable`; any answer it gives, a problem document too, reaches the caller as
it came. Nothing is retried and no redirect is followed. Needs ``tuga[client]`` and
asyncio.
"""

from __future__ import annotations

import asyncio
import json as _json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Self

from tuga._errors import TugaError
from tuga._keys import client_keys
from tuga._services import Address, SourceUnavailable, services

try:
    import httpx
except ImportError:
    raise TugaError(
        "missing_dependency",
        "tuga.client needs httpx: install tuga[client]",
        {"reason": "extra_missing", "extra": "client"},
    ) from None

from tuga._recorded import TARGET, Recorder, Replay

__all__ = [
    "Address",
    "Answer",
    "ServiceClient",
    "SourceUnavailable",
    "StreamedAnswer",
    "connect",
    "replay",
    "services",
]

Headers = Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[tuple[bytes, bytes]]

_API: Final = "/api/v1/"
_KEEP_ALIVE_S: Final = 2.0  # below a server's own (uvicorn: 5 s), which would win
_TARGET_FORM: Final = re.compile(r"[!-\"$-~]+")  # as a URL writes it, no fragment
_DOTS: Final = re.compile(r"/(?:\.|%2e){1,2}(?:/|$)", re.IGNORECASE)
_HOP_BY_HOP: Final = frozenset(  # RFC 9110 7.6.1
    {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-connection"}
    | {b"te", b"trailer", b"transfer-encoding", b"upgrade"}
)


@dataclass(frozen=True)
class _Answered:
    """The status and the headers of an answer, without those of its connection."""

    status: int
    headers: tuple[tuple[bytes, bytes], ...]

    def header(self, name: str) -> str | None:
        """Return the first value of a header; None without it."""
        wanted = name.lower().encode("latin-1")
        for known, value in self.headers:
            if known == wanted:
                return value.decode("latin-1")
        return None


@dataclass(frozen=True)
class Answer(_Answered):
    """A whole answer of a service, whatever its status.

    Attributes
    ----------
    status : int
        The HTTP status.
    headers : tuple of (bytes, bytes)
        The headers as ASGI has them, their names in lower case.
    body : bytes
        The body as it came.
    """

    body: bytes

    def json(self) -> Any:
        """Return the body read as JSON."""
        return _json.loads(self.body)


@dataclass(frozen=True)
class StreamedAnswer(_Answered):
    """An answer whose body is still on its way.

    Attributes
    ----------
    status : int
        The HTTP status.
    headers : tuple of (bytes, bytes)
        The headers as ASGI has them, their names in lower case.
    """

    _service: str
    _stream: httpx.AsyncByteStream
    _idle: float

    async def chunks(self) -> AsyncIterator[bytes]:
        """Yield the body's bytes as they come, never decoded or joined.

        Raises
        ------
        SourceUnavailable
            When the service breaks the body off or sends nothing for the client's
            ``idle_timeout``; an event stream may be silent for any time.
        """
        kind = (self.header("content-type") or "").partition(";")[0].strip().lower()
        idle = None if kind == "text/event-stream" else self._idle
        coming = aiter(self._stream)
        while True:
            try:
                async with asyncio.timeout(idle):
                    chunk = await anext(coming)
            except StopAsyncIteration:
                return
            except TimeoutError:
                raise _silent(self._service, self._idle) from None
            except httpx.TransportError as error:
                raise _failed(self._service, error) from None
            yield chunk


class ServiceClient:
    """The client of one service; `connect` makes it from a deployment's settings.

    It keeps connections open: use it in one event loop and close it, as an
    ``async with`` does.

    Parameters
    ----------
    service : str
        The service's name, which every error names.
    address : Address or None
        Where it is; None raises `SourceUnavailable` at each call.
    key : str, optional
        The caller's key to it.
    timeout : float, optional
        The seconds a service has to answer: `request` its whole answer, `stream` its
        status and headers once the request is sent.
    connect_timeout : float, optional
        The seconds to a connection.
    idle_timeout : float, optional
        The seconds a streamed body may stand still.
    max_connections : int, optional
        Connections at one time; each open stream holds one.
    transport : httpx.AsyncBaseTransport, optional
        What carries the requests, such as `httpx.ASGITransport` in tests.
    """

    def __init__(
        self,
        service: str,
        address: Address | None,
        *,
        key: str | None = None,
        timeout: float = 30,
        connect_timeout: float = 5,
        idle_timeout: float = 60,
        max_connections: int = 100,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.service = service
        self.address = address
        self.timeout = timeout
        self._key = key
        self._idle = idle_timeout
        self._limits = {
            "connect": connect_timeout,
            "pool": connect_timeout,
            "write": idle_timeout,
            "read": None,  # `stream` and `chunks` keep the time
        }
        self._transport = transport or _http(max_connections)

    async def __aenter__(self) -> Self:
        """Return the client."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Close the client."""
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connections."""
        await self._transport.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        headers: Headers = (),
        content: bytes = b"",
        json: Any = None,
        timeout: float | None = None,
    ) -> Answer:
        """Send a request and return the whole answer, whatever its status.

        Parameters
        ----------
        method : str
            The method.
        path : str
            The path with its query, as a URL writes it: below ``/api/v1/``, or with a
            slash first below the service's address.
        headers : Mapping or sequence of pairs, optional
            The headers to send; the client adds the key and what HTTP needs.
        content : bytes, optional
            The body.
        json : optional
            The body as JSON, in place of `content`.
        timeout : float, optional
            The seconds for the whole answer, in place of the client's.

        Raises
        ------
        SourceUnavailable
            When the service does not answer in time or at all.
        """
        sent = httpx.Headers(headers)
        if json is not None:
            content = _json.dumps(json, ensure_ascii=False).encode()
            sent.setdefault("Content-Type", "application/json")
        seconds = self.timeout if timeout is None else timeout
        try:
            async with (
                asyncio.timeout(seconds) as whole,
                self.stream(
                    method, path, headers=sent.raw, content=content, timeout=seconds
                ) as answer,
            ):
                body = b"".join([chunk async for chunk in answer.chunks()])
        except TimeoutError:
            if not whole.expired():
                raise
            raise _silent(self.service, seconds) from None
        return Answer(answer.status, answer.headers, body)

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        path: str,
        *,
        headers: Headers = (),
        content: bytes | AsyncIterator[bytes] = b"",
        timeout: float | None = None,
    ) -> AsyncIterator[StreamedAnswer]:
        """Send a request and give its answer while the body is on its way.

        Parameters
        ----------
        method, path, headers
            As in `request`.
        content : bytes or async iterator of bytes, optional
            The body; an iterator's chunks are sent as they come, for as long as they
            come, and its errors reach the caller.
        timeout : float, optional
            The seconds to the answer's status and headers, in place of the client's.

        Raises
        ------
        SourceUnavailable
            When the service does not answer in time or at all.
        """
        seconds = self.timeout if timeout is None else timeout
        response = await self._answered(method, path, headers, content, seconds)
        try:
            assert isinstance(response.stream, httpx.AsyncByteStream)
            yield StreamedAnswer(
                response.status_code,
                _end_to_end(response.headers.raw),
                self.service,
                response.stream,
                self._idle,
            )
        finally:
            await response.aclose()

    async def _answered(
        self,
        method: str,
        path: str,
        headers: Headers,
        content: bytes | AsyncIterator[bytes],
        seconds: float,
    ) -> httpx.Response:
        target = _target(path)
        if self.address is None:
            raise SourceUnavailable(
                self.service,
                "service_not_configured",
                "has no address in [nogat.services] of nogat.toml",
            )
        base = httpx.URL(self.address.url)
        raw_path = base.raw_path.rstrip(b"/") + target.encode("ascii")
        sent = httpx.Headers(headers)
        sent.pop("Authorization", None)
        if self._key is not None:
            sent["Authorization"] = f"Bearer {self._key}"
        try:
            async with asyncio.timeout(seconds) as limit:
                request = httpx.Request(
                    method,
                    base.copy_with(raw_path=raw_path),
                    headers=sent,
                    content=(content or None)
                    if isinstance(content, bytes)
                    else _untimed(content, limit, seconds),
                    extensions={"timeout": self._limits, TARGET: target},
                )
                return await self._transport.handle_async_request(request)
        except TimeoutError:
            if not limit.expired():  # of the caller's own body
                raise
            raise _silent(self.service, seconds) from None
        except httpx.LocalProtocolError:  # what the caller sends is no request
            raise
        except httpx.TransportError as error:
            raise _failed(self.service, error) from None


def connect(
    service: str,
    *,
    caller: str,
    environ: Mapping[str, str] | None = None,
    directory: Path | None = None,
    timeout: float = 30,
    connect_timeout: float = 5,
    idle_timeout: float = 60,
    max_connections: int = 100,
    record: Path | None = None,
) -> ServiceClient:
    """Return the client of a service of this deployment.

    Its address is the entry of ``[nogat.services]``, its key that of the last line
    naming the caller in ``keys/<tool>-front.key``, else in the file
    ``<TOOL>_FRONT_KEY_FILE`` names. Without a key file it sends no key.

    Parameters
    ----------
    service : str
        The service's name in the address table; one the table lacks answers every call
        with `SourceUnavailable`.
    caller : str
        The caller's name in the key file: its tool, or ``latarnik``.
    environ, directory : Mapping, Path, optional
        As in `tuga.client_keys`.
    timeout, connect_timeout, idle_timeout, max_connections : optional
        As in `ServiceClient`.
    record : Path, optional
        A file of the caller's tests that takes every whole answer, for `replay`.

    Raises
    ------
    TugaError
        When the settings or the key file cannot be used, or the file does not name
        the caller.
    """
    address = services(environ=environ, directory=directory).get(service)
    key = None
    if address is not None:
        keys = client_keys(address.tool, environ=environ, directory=directory)
        key = keys.key_of(caller) if keys is not None else None
        if keys is not None and key is None:
            raise TugaError(
                "data_error",
                f"the key file of {address.tool} names no client {caller}",
                {"reason": "client_not_named", "tool": address.tool, "client": caller},
            )
    transport = None
    if record is not None:
        transport = Recorder(_http(max_connections), record)
    return ServiceClient(
        service,
        address,
        key=key,
        timeout=timeout,
        connect_timeout=connect_timeout,
        idle_timeout=idle_timeout,
        max_connections=max_connections,
        transport=transport,
    )


def replay(service: str, path: Path) -> ServiceClient:
    """Return a client of recorded answers, without settings, a key or a network.

    A request the file does not hold raises `LookupError`.

    Parameters
    ----------
    service : str
        The service's name.
    path : Path
        The file `connect` recorded.
    """
    address = Address(service, service, "http://recorded.invalid")
    return ServiceClient(service, address, transport=Replay(path))


def _http(max_connections: int) -> httpx.AsyncHTTPTransport:
    # a transport alone: no proxy of the environment, cookie, redirect or retry
    limits = httpx.Limits(
        max_connections=max_connections, keepalive_expiry=_KEEP_ALIVE_S
    )
    return httpx.AsyncHTTPTransport(limits=limits)


def _target(path: str) -> str:
    """Return a request's path and query below the service's address.

    A path with a ``.`` or ``..`` segment is refused: on its way it could become
    another than the one its caller checked.
    """
    target = path if path.startswith("/") else _API + path
    if not _TARGET_FORM.fullmatch(target) or _DOTS.search(target.partition("?")[0]):
        raise ValueError("the path is not one a URL can hold")
    return target


async def _untimed(
    content: AsyncIterator[bytes], limit: asyncio.Timeout, seconds: float
) -> AsyncIterator[bytes]:
    """Yield a body's chunks; the time to answer runs from its end."""
    limit.reschedule(None)
    async for chunk in content:
        yield chunk
    limit.reschedule(asyncio.get_running_loop().time() + seconds)


def _end_to_end(
    headers: Sequence[tuple[bytes, bytes]],
) -> tuple[tuple[bytes, bytes], ...]:
    """Return an answer's headers without those of its connection."""
    lower = [(name.lower(), value) for name, value in headers]
    named = {
        name.strip().lower()
        for known, value in lower
        if known == b"connection"
        for name in value.split(b",")
    }
    return tuple(pair for pair in lower if pair[0] not in _HOP_BY_HOP | named)


def _silent(service: str, seconds: float) -> SourceUnavailable:
    return SourceUnavailable(service, "timeout", f"did not answer within {seconds:g} s")


def _failed(service: str, error: httpx.TransportError) -> SourceUnavailable:
    if isinstance(error, httpx.TimeoutException):
        return SourceUnavailable(service, "timeout", "did not answer in time")
    kind = type(error).__name__  # its text may hold an address
    return SourceUnavailable(service, "connection_failed", f"does not answer: {kind}")
