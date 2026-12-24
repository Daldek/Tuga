"""What a web page of another site can make a person's browser send (AGI-6.9).

A page may point its own name at this computer and read the server as its own site (DNS
rebinding), or post to it without reading the answer. A caller that is no browser sends
no ``Origin`` and no ``Sec-Fetch-Site`` and passes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from ipaddress import ip_address
from typing import Any, Final
from urllib.parse import urlsplit

from tuga._asgi import header, host
from tuga._errors import TugaError
from tuga._problems import Problem, problem

__all__ = ["Guard"]

_READING: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_NAME: Final = re.compile(r"[a-z0-9._-]+")
_TYPE: Final = re.compile(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+")


class Guard:
    """The hosts a server answers for and the bodies it takes.

    Parameters
    ----------
    hosts : iterable of str
        Names, or addresses of pages (``https://gamma.example/``) for the names in
        them, beside this computer's own; a port is not compared.
    content_types : iterable of str
        The types of a ``POST``'s body.

    Raises
    ------
    TugaError
        When a host or a type is none.
    """

    def __init__(self, hosts: Iterable[str], content_types: Iterable[str]) -> None:
        self._hosts = frozenset(_name(entry) for entry in _several("hosts", hosts))
        types = _several("content_types", content_types)
        self._types = tuple(entry.strip().lower() for entry in types)
        for entry in self._types:
            if not _TYPE.fullmatch(entry):
                raise _unusable("content type", entry)

    def foreign(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why a request is another site's; None when it may pass."""
        asked = host(scope)
        if header(scope, b"host") and (asked is None or not self._answers(asked[1])):
            return problem(
                scope,
                "forbidden",
                {
                    "en": "This server does not answer for the host asked for",
                    "pl": "Ten serwer nie odpowiada pod podaną nazwą hosta",
                },
                reason="invalid_host",
                hint={
                    "en": "Use the server's own address, or name the host in its "
                    "settings.",
                    "pl": "Użyj adresu serwera albo podaj nazwę w jego ustawieniach.",
                },
            )
        # a page of any site may open a WebSocket, and reads it
        writes = scope["type"] == "websocket" or scope["method"] not in _READING
        if writes and self._cross_site(scope):
            return problem(
                scope,
                "forbidden",
                {
                    "en": "A page of another site may not write here",
                    "pl": "Strona z innej witryny nie może tu niczego zmieniać",
                },
                reason="cross_site",
            )
        return None

    def unread(self, scope: Mapping[str, Any]) -> Problem | None:
        """Return why the body of a ``POST`` is not taken; None when it is."""
        if scope.get("method") != "POST":
            return None
        kinds = header(scope, b"content-type")
        if not header(scope, b"transfer-encoding"):
            length = header(scope, b"content-length")
            if length == ["0"] or not (length or kinds):
                return None  # no body
        kind = kinds[0].partition(";")[0].strip().lower() if len(kinds) == 1 else ""
        if kind in self._types:
            return None
        taken = ", ".join(self._types)
        return problem(
            scope,
            "validation_error",
            {
                "en": f"The body's Content-Type is not one this server takes: {taken}",
                "pl": f"Content-Type treści nie jest przyjmowany; przyjmowane: {taken}",
            },
            reason="content_type",
            details={"allowed": list(self._types)},
        )

    def _cross_site(self, scope: Mapping[str, Any]) -> bool:
        sites = header(scope, b"sec-fetch-site")
        if sites in (["same-origin"], ["none"]):
            return False
        origins = header(scope, b"origin")
        if sites == ["cross-site"] or not origins:
            return bool(sites)
        # "same-site" is another host of the same domain, or an old browser said none
        return not all(self._answers(_origin(origin)) for origin in origins)

    def _answers(self, name: str) -> bool:
        return name in self._hosts or _is_this_computer(name)


def _several(setting: str, values: Iterable[str]) -> Iterable[str]:
    if isinstance(values, str):  # its letters would each be an entry
        raise ValueError(f"{setting} is a list of strings, not one")
    return values


def _name(entry: str) -> str:
    """Return the host a name or a page's address gives, as `host` returns it."""
    text = entry.strip().lower()
    name = _origin(text if "://" in text else f"//{text}")
    if not name:
        raise _unusable("host", entry)
    return name


def _origin(address: str) -> str:
    """Return the host of an ``Origin`` or an address; empty for ``null``."""
    try:
        name = (urlsplit(address.lower()).hostname or "").rstrip(".")
    except ValueError:
        return ""
    if ":" in name:
        return f"[{name}]"
    return name if _NAME.fullmatch(name) else ""


def _is_this_computer(name: str) -> bool:
    if name == "localhost":
        return True
    try:
        return ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


def _unusable(what: str, entry: str) -> TugaError:
    return TugaError(
        "validation_error",
        f"{entry!r} is no {what}",
        {"reason": f"{what.replace(' ', '_')}_invalid", "value": entry},
    )
