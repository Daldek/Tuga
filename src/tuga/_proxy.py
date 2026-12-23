"""What a proxy says of a request: its client, its scheme and its prefix (AGI-6.9).

The layer reads ``X-Forwarded-For``, ``X-Forwarded-Proto`` and ``X-Forwarded-Prefix``
of a request it believes and no other header of a proxy. A value it cannot read is no
value, never a guess.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from ipaddress import (
    IPv4Address,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)
from typing import Any, Final

from tuga._asgi import header
from tuga._errors import TugaError

__all__ = [
    "TrustedProxies",
    "counted_as",
    "forwarded_prefix",
    "forwarded_scheme",
    "peer_of",
]

Address = IPv4Address | IPv6Address
_UNIX: Final = "unix"
_NODE: Final = re.compile(  # with a port, or in brackets
    r"\[(?P<six>[^\]]*)\](?::[0-9]{1,5})?|(?P<four>[0-9.]+):[0-9]{1,5}"
)
_SCHEME: Final = re.compile(r"(?:http|ws)(?P<secure>s?)", re.IGNORECASE)
_PREFIX: Final = re.compile(r"(?:/(?!\.{1,2}(?:/|$))[A-Za-z0-9._~-]+)*/?")


def _address(text: str) -> Address | None:
    """Return the address a peer or a proxy names; None when it is no address.

    An IPv4 address that an IPv6 socket gives (``::ffff:192.0.2.1``) is that address.
    """
    text = text.strip()
    if "%" in text:  # a zone is free text and of no use beyond its own link
        return None
    node = _NODE.fullmatch(text)
    try:
        address = ip_address((node["six"] or node["four"] or "") if node else text)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def peer_of(scope: Mapping[str, Any]) -> Address | str:
    """Return who opened the connection: an address, or ``unix`` for none."""
    client = scope.get("client")
    if not client or not client[0]:
        return _UNIX
    host = str(client[0])
    return _address(host.partition("%")[0]) or host


def counted_as(client: Address | str) -> str:
    """Return the name a client is limited under: an IPv6 one's is its /64 network.

    One subscriber holds a whole /64 and could take a new address for each request.
    """
    if isinstance(client, IPv6Address):
        return str(IPv6Network((int(client) >> 64 << 64, 64)))
    return str(client)


class TrustedProxies:
    """The proxies whose word about a request the server takes.

    Parameters
    ----------
    proxies : str or iterable of str
        Addresses, networks (``172.18.0.0/16``) and ``unix``, every peer of a Unix
        socket; a string separates them with commas. None of them trusts nobody.

    Raises
    ------
    TugaError
        When one is none of these, a host's name or ``*`` for instance.
    """

    def __init__(self, proxies: str | Iterable[str]) -> None:
        listed = proxies.split(",") if isinstance(proxies, str) else proxies
        names = {name.strip() for name in listed} - {""}
        self._unix = _UNIX in names
        self._networks = []
        for name in sorted(names - {_UNIX}):
            try:
                self._networks.append(ip_network(name))
            except ValueError:
                raise TugaError(
                    "validation_error",
                    f"the trusted proxy {name!r} is no address, no network and not "
                    f"{_UNIX!r}",
                    {"reason": "trusted_proxy_invalid", "value": name},
                ) from None

    def trusts(self, peer: Address | str) -> bool:
        """Whether a peer is one of the proxies."""
        if isinstance(peer, str):
            return self._unix and peer == _UNIX
        return any(peer in network for network in self._networks)

    def client(self, peer: Address | str, scope: Mapping[str, Any]) -> Address | str:
        """Return the client a request comes from.

        From a trusted peer, the right-most address of ``X-Forwarded-For`` that is no
        trusted proxy, or the left-most when all are. Left of an entry that is no
        address nothing is believed: the client is then the proxy that sent it.
        """
        client = peer
        if self.trusts(peer):
            hops = ",".join(header(scope, b"x-forwarded-for")).split(",")
            for hop in reversed(hops):
                address = _address(hop)
                if address is None:
                    break
                client = address
                if not self.trusts(address):
                    break
        return client


def forwarded_scheme(scope: Mapping[str, Any]) -> str | None:
    """Return the scheme ``X-Forwarded-Proto`` names, as this connection writes it.

    None without one, with one that is not HTTP's and with several, which do not say
    whose connection each is.
    """
    values = header(scope, b"x-forwarded-proto")
    found = _SCHEME.fullmatch(values[0].strip()) if len(values) == 1 else None
    if found is None:
        return None
    kind = "ws" if scope["type"] == "websocket" else "http"
    return kind + found["secure"].lower()


def forwarded_prefix(scope: Mapping[str, Any]) -> str | None:
    """Return the path ``X-Forwarded-Prefix`` names, without a slash at its end.

    None without one and with one that is no plain absolute path: a link built from it
    could name another host.
    """
    values = header(scope, b"x-forwarded-prefix")
    value = values[0].strip() if len(values) == 1 else ""
    return value.rstrip("/") if value and _PREFIX.fullmatch(value) else None
