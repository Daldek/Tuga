"""Problem documents: ``application/problem+json`` with a registry code (AGI-6.3)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from tuga._asgi import Receive, Scope, Send, answer, header, url_path
from tuga._errors import registry

__all__ = ["Problem", "Text", "problem"]

Text = str | Mapping[str, str]
_PAGE: Final = "https://github.com/Daldek/Nogat/blob/main/standards/ERROR_REGISTRY.md"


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


def _said(text: Text, language: str) -> str:
    return text if isinstance(text, str) else text.get(language, text["en"])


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
        await answer(scope, send, self.status, self.headers, body)


def problem(
    scope: Mapping[str, Any],
    code: str,
    message: Text,
    *,
    reason: str,
    details: Mapping[str, Any] | None = None,
    hint: Text | None = None,
    headers: Mapping[str, str] | None = None,
) -> Problem:
    """Return the problem of a request.

    Parameters
    ----------
    scope : Mapping
        The request's ASGI scope: its path and its ``Accept-Language``.
    code : str
        A code of Nogat's error registry, which gives the status and the title.
    message : str or Mapping
        What is wrong, in English, or by language: ``{"en": …, "pl": …}``.
    reason : str
        ``details.reason``, a snake_case code.
    details : Mapping, optional
        More details.
    hint : str or Mapping, optional
        What the caller can do, as `message`.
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
        "detail": _said(message, language),
        "instance": url_path(str(scope.get("path", ""))),
        "code": code,
        "details": {"reason": reason, **(details or {})},
    }
    if hint:
        body["hint"] = _said(hint, language)
    sent = {
        "Content-Type": "application/problem+json",
        "Content-Language": language,
        "Vary": "Accept-Language",
        "Cache-Control": "no-store",
        **(headers or {}),
    }
    return Problem(status, body, sent)
