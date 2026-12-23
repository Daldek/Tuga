"""What the layer reads of an ASGI request and how it answers one."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any, Final
from urllib.parse import quote

__all__ = [
    "ASGIApp",
    "Message",
    "Receive",
    "Scope",
    "Send",
    "answer",
    "header",
    "host",
    "path_of",
    "url_path",
]

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_HOST: Final = re.compile(
    r"(?P<name>[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?"
)


def header(scope: Mapping[str, Any], name: bytes) -> list[str]:
    """Return every value of a request header, as the client sent them."""
    return [v.decode("latin-1") for n, v in scope.get("headers", []) if n == name]


def host(scope: Mapping[str, Any]) -> tuple[str, str] | None:
    """Return the request's ``Host`` and its name alone; None without a usable one."""
    values = header(scope, b"host")
    found = _HOST.fullmatch(values[0]) if len(values) == 1 else None
    return (found[0], found["name"].lower()) if found else None


def path_of(scope: Mapping[str, Any]) -> str:
    """Return the request's path below the prefix the app is mounted under."""
    path, root = str(scope.get("path", "")), str(scope.get("root_path", ""))
    if root and (path == root or path.startswith(f"{root}/")):
        path = path[len(root) :]
    return path or "/"


def url_path(path: str) -> str:
    """Return a decoded path as a URL writes it (RFC 3986 3.3)."""
    return quote(path, safe="/:@!$&'()*+,;=", errors="replace")


async def answer(
    scope: Mapping[str, Any],
    send: Send,
    status: int,
    headers: Mapping[str, str],
    body: bytes,
) -> None:
    """Send a whole answer; to a ``HEAD`` request without its body."""
    sent = {**headers, "Content-Length": str(len(body))}
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in sent.items()
            ],
        }
    )
    if scope.get("method") == "HEAD":
        body = b""
    await send({"type": "http.response.body", "body": body})
