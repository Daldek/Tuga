"""A service's answers in a file of its caller's tests: recorded and replayed."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Final

import httpx

__all__ = ["TARGET", "Recorder", "Replay"]

TARGET: Final = "tuga.target"
"""The extension of a request that holds its path below the service's address."""

_SCHEMA: Final = "tuga-recorded/1"
# of the moment or the connection, or a credential
_LEFT_OUT: Final = frozenset(
    {b"connection", b"date", b"keep-alive", b"server", b"set-cookie"}
    | {b"transfer-encoding"}
)


class _Copied(httpx.AsyncByteStream):
    """A stream that hands its bytes on as they come and keeps a copy."""

    def __init__(
        self,
        stream: httpx.AsyncByteStream,
        ended: Callable[[bytes], None],
    ) -> None:
        self._stream = stream
        self._ended = ended

    async def __aiter__(self) -> AsyncIterator[bytes]:
        copy = bytearray()
        async for chunk in self._stream:
            copy += chunk
            yield chunk
        self._ended(bytes(copy))

    async def aclose(self) -> None:
        await self._stream.aclose()


class Recorder(httpx.AsyncBaseTransport):
    """A transport that writes each whole answer passing it into a file.

    The file starts empty and never holds a key: of a request it keeps the method, the
    path and the body, no header.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport, path: Path) -> None:
        self._inner = inner
        self._path = path
        self._calls: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        call: dict[str, Any] = {
            "method": request.method,
            "path": request.extensions[TARGET],
            "sent": "",
        }

        def sent(body: bytes) -> None:
            call["sent"] = _written(body)

        def answered(body: bytes) -> None:
            call["body"] = _written(body)
            self._calls.append(call)
            document = {"schema": _SCHEMA, "calls": self._calls}
            text = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
            self._path.write_text(text, encoding="utf-8", newline="\n")

        assert isinstance(request.stream, httpx.AsyncByteStream)
        request.stream = _Copied(request.stream, sent)
        response = await self._inner.handle_async_request(request)
        assert isinstance(response.stream, httpx.AsyncByteStream)
        call["status"] = response.status_code
        call["headers"] = [
            [name.decode("latin-1"), value.decode("latin-1")]
            for name, value in response.headers.raw
            if name.lower() not in _LEFT_OUT
        ]
        response.stream = _Copied(response.stream, answered)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class Replay(httpx.AsyncBaseTransport):
    """A transport that answers from a recorded file and opens no connection.

    A request is known by its method, path and body. One recorded more than once gets
    its answers in their order, then the last again.
    """

    def __init__(self, path: Path) -> None:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("schema") != _SCHEMA:
            raise ValueError(f"{path} is no {_SCHEMA} document")
        self._path = path
        self._answers: dict[tuple[str, str, bytes], list[dict[str, Any]]] = {}
        for call in document["calls"]:
            key = (call["method"], call["path"], _read(call["sent"]))
            self._answers.setdefault(key, []).append(call)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        target = request.extensions[TARGET]
        found = self._answers.get((request.method, target, await request.aread()))
        if not found:
            raise LookupError(
                f"{self._path} holds no answer to this {request.method} {target}: "
                "record it again"
            )
        call = found.pop(0) if len(found) > 1 else found[0]
        return httpx.Response(
            call["status"],
            headers=[tuple(pair) for pair in call["headers"]],
            stream=httpx.ByteStream(_read(call["body"])),
        )


def _written(body: bytes) -> str | dict[str, str]:
    """Return a body as text, or in Base64 when it is none."""
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(body).decode("ascii")}


def _read(written: str | dict[str, str]) -> bytes:
    if isinstance(written, str):
        return written.encode()
    return base64.b64decode(written["base64"])
