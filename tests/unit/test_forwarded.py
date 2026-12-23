"""Whose word about a request is taken and what is read of it (AGI-6.9)."""

from __future__ import annotations

from typing import Any

import pytest

from tuga import TugaError
from tuga._proxy import TrustedProxies, forwarded_prefix, forwarded_scheme, peer_of

PROXIES = "127.0.0.1, ::1, 172.18.0.0/16, 2001:db8:1::/64"


def _scope(peer: str | None, name: str = "", *values: str, kind: str = "http") -> Any:
    headers = [(name.encode(), value.encode("latin-1")) for value in values]
    return {"type": kind, "client": peer and (peer, 1), "headers": headers}


def _client(proxies: str, peer: str | None, *forwarded: str) -> str:
    scope = _scope(peer, "x-forwarded-for", *forwarded)
    return str(TrustedProxies(proxies).client(peer_of(scope), scope))


@pytest.mark.parametrize(
    ("peer", "forwarded", "client"),
    [
        ("192.0.2.9", ["198.51.100.7"], "192.0.2.9"),  # forged
        ("2001:db8:2::1", ["198.51.100.7"], "2001:db8:2::1"),
        ("testclient", ["198.51.100.7"], "testclient"),
        ("127.0.0.1", [], "127.0.0.1"),
        ("127.0.0.1", ["198.51.100.7"], "198.51.100.7"),
        ("127.0.0.1", ["203.0.113.66, 198.51.100.7"], "198.51.100.7"),
        ("127.0.0.1", ["203.0.113.66", "198.51.100.7"], "198.51.100.7"),  # repeated
        ("127.0.0.1", ["198.51.100.7, 172.18.0.3 ,172.18.0.4"], "198.51.100.7"),
        ("127.0.0.1", ["198.51.100.7", "2001:db8:1::5"], "198.51.100.7"),
        ("127.0.0.1", ["172.18.0.3, 172.18.0.4"], "172.18.0.3"),  # all are proxies
        ("127.0.0.1", ["198.51.100.7:4711"], "198.51.100.7"),
        ("127.0.0.1", ["[2001:db8:2::7]:4711"], "2001:db8:2::7"),
        ("127.0.0.1", ["[2001:db8:2::7]"], "2001:db8:2::7"),
        ("127.0.0.1", ["2001:DB8:2:0::7"], "2001:db8:2::7"),
        ("::1", ["::ffff:198.51.100.7"], "198.51.100.7"),
        ("::ffff:127.0.0.1", ["198.51.100.7"], "198.51.100.7"),
        ("0:0:0:0:0:0:0:1", ["198.51.100.7"], "198.51.100.7"),
        # nothing left of what is no address is believed
        ("127.0.0.1", ["unknown"], "127.0.0.1"),
        ("127.0.0.1", [""], "127.0.0.1"),
        ("127.0.0.1", ["203.0.113.66, "], "127.0.0.1"),
        ("127.0.0.1", ["203.0.113.66, evil, 172.18.0.4"], "172.18.0.4"),
        ("127.0.0.1", ["198.51.100.7:port"], "127.0.0.1"),
        ("127.0.0.1", ["[2001:db8:2::7"], "127.0.0.1"),
        ("127.0.0.1", ["2001:db8:2::7%4 <b>"], "127.0.0.1"),
        ("127.0.0.1", ["[2001:db8:2::7%4]:1"], "127.0.0.1"),
        ("fe80::1%eth0", ["198.51.100.7"], "fe80::1"),
    ],
)
def test_the_client_is_the_right_most_address_no_proxy_has(
    peer: str, forwarded: list[str], client: str
) -> None:
    assert _client(PROXIES, peer, *forwarded) == client


def test_a_unix_socket_is_believed_only_when_named() -> None:
    assert _client("127.0.0.1", None, "198.51.100.7") == "unix"
    assert _client("unix", None, "198.51.100.7") == "198.51.100.7"
    assert _client("unix", "", "198.51.100.7") == "198.51.100.7"
    assert _client("unix", "127.0.0.1", "198.51.100.7") == "127.0.0.1"
    assert _client("unix", None, "198.51.100.7, unix") == "unix"


def test_an_empty_list_trusts_nobody() -> None:
    assert _client("", "127.0.0.1", "198.51.100.7") == "127.0.0.1"


@pytest.mark.parametrize("name", ["*", "nginx", "172.18.0.5/16", "127.0.0.1:80"])
def test_a_proxy_that_is_no_address_stops_the_start(name: str) -> None:
    with pytest.raises(TugaError) as caught:
        TrustedProxies(["127.0.0.1", name])
    assert caught.value.code == "validation_error"
    assert caught.value.details == {"reason": "trusted_proxy_invalid", "value": name}


@pytest.mark.parametrize(
    ("values", "scheme"),
    [
        (["https"], "https"),
        (["HTTP "], "http"),
        (["wss"], "https"),
        ([], None),
        ([""], None),
        (["javascript"], None),
        (["https, http"], None),
        (["https", "http"], None),
    ],
)
def test_one_scheme_of_http_is_read(values: list[str], scheme: str | None) -> None:
    assert forwarded_scheme(_scope(None, "x-forwarded-proto", *values)) == scheme


def test_a_websocket_has_its_own_schemes() -> None:
    scope = _scope(None, "x-forwarded-proto", "https", kind="websocket")
    assert forwarded_scheme(scope) == "wss"


@pytest.mark.parametrize(
    ("values", "prefix"),
    [
        (["/gamma"], "/gamma"),
        (["/tools/gamma-2/"], "/tools/gamma-2"),
        (["/"], ""),
        ([], None),
        ([""], None),
        (["gamma"], None),
        (["//evil.example"], None),
        (["/a//evil.example"], None),
        (["/a/../b"], None),
        (["/."], None),
        (["/..."], "/..."),
        (["/a?b"], None),
        (["/a#b"], None),
        (['/a"b'], None),
        (["/a\\b"], None),
        (["/a, /b"], None),
        (["/a", "/b"], None),
    ],
)
def test_a_prefix_is_a_plain_absolute_path(
    values: list[str], prefix: str | None
) -> None:
    assert forwarded_prefix(_scope(None, "x-forwarded-prefix", *values)) == prefix
