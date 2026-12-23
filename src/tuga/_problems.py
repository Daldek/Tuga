"""Problem documents: ``application/problem+json`` with a registry code (AGI-6.3)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any, Final

from tuga._errors import registry

__all__ = ["Problem", "header", "problem"]

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

_PAGE: Final = "https://github.com/Daldek/Nogat/blob/main/standards/ERROR_REGISTRY.md"


def header(scope: Mapping[str, Any], name: bytes) -> list[str]:
    """Return every value of a request header, as the client sent them."""
    return [v.decode("latin-1") for n, v in scope.get("headers", []) if n == name]


def _language(scope: Mapping[str, Any]) -> str:
    """Return ``pl`` when ``Accept-Language`` prefers Polish, else ``en`` (AGI-6.4)."""
    best, language = 0.0, "en"
    for item in ",".join(header(scope, b"accept-language")).split(","):
        tag, _, rest = item.strip().partition(";")
        key, _, number = rest.strip().partition("=")
        try:
            weight = float(number) if key.strip() == "q" else 1.0
        except ValueError:
            weight = 0.0
        if tag and weight > best:
            best, language = weight, tag.strip().lower().partition("-")[0]
    return "pl" if language == "pl" else "en"


@dataclass(frozen=True)
class Problem:
    """An error answer, itself an ASGI application that sends it.

    Attributes
    ----------
    status : int
        The HTTP status.
    body : dict
        The document.
    headers : dict
        The headers but ``Content-Length``.
    """

    status: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the answer; to a `HEAD` request without its body."""
        body = json.dumps(self.body, ensure_ascii=False).encode()
        headers = {**self.headers, "Content-Length": str(len(body))}
        await send(
            {
                "type": "http.response.start",
                "status": self.status,
                "headers": [
                    (name.lower().encode("latin-1"), value.encode("latin-1"))
                    for name, value in headers.items()
                ],
            }
        )
        if scope.get("method") == "HEAD":
            body = b""
        await send({"type": "http.response.body", "body": body})


def problem(
    scope: Mapping[str, Any],
    code: str,
    message: str,
    *,
    reason: str,
    details: Mapping[str, Any] | None = None,
    hint: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Problem:
    """Return the problem of a request.

    Parameters
    ----------
    scope : Mapping
        The request's ASGI scope: its path and its ``Accept-Language``.
    code : str
        A code of Nogat's error registry, which gives the status and the title.
    message : str
        What is wrong, in English.
    reason : str
        ``details.reason``, a snake_case code.
    details : Mapping, optional
        More details.
    hint : str, optional
        What the caller can do.
    headers : Mapping, optional
        More headers, such as ``Retry-After``.
    """
    entry = registry()[code]
    language = _language(scope)
    status = int(entry["http_status"] or 503)
    body: dict[str, Any] = {
        "type": f"{_PAGE}#{code}",
        "title": entry[f"title_{language}"],
        "status": status,
        "detail": message,
        "instance": str(scope.get("path", "")),
        "code": code,
        "details": {"reason": reason, **(details or {})},
    }
    if hint:
        body["hint"] = hint
    sent = {
        "Content-Type": "application/problem+json",
        "Content-Language": language,
        "Vary": "Accept-Language",
        "Cache-Control": "no-store",
        **(headers or {}),
    }
    return Problem(status, body, sent)
