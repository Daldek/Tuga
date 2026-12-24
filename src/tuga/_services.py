"""Where the computations of a deployment are: ``[nogat.services]`` (DEV-18.1)."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from tuga._errors import TugaError
from tuga._keys import config_dir

__all__ = ["Address", "SourceUnavailable", "services"]

_TOOL: Final = re.compile(r"[a-z][a-z0-9-]*")
_URL: Final = re.compile(r"https?://[^\s/?#@\\]+(?:/[^\s?#\\]*)?")


class SourceUnavailable(TugaError):
    """A service does not answer, or the address table lacks it (AGI-6.3).

    Its details hold ``service`` and ``reason``: ``service_not_configured``,
    ``connection_failed`` or ``timeout``; its message names no address.
    """

    def __init__(self, service: str, reason: str, what: str) -> None:
        super().__init__(
            "source_unavailable",
            f"The service {service} {what}",
            {"reason": reason, "service": service},
        )


@dataclass(frozen=True)
class Address:
    """An entry of the address table.

    Attributes
    ----------
    service : str
        The service's name, the entry's key.
    tool : str
        The tool that serves it, whose key file a caller reads.
    url : str
        Its server's base address, without a slash at its end.
    """

    service: str
    tool: str
    url: str


def services(
    *, environ: Mapping[str, str] | None = None, directory: Path | None = None
) -> dict[str, Address]:
    """Return the address table of ``nogat.toml`` by service; empty without one.

    Parameters
    ----------
    environ : Mapping, optional
        Environment to read ``NOGAT_CONFIG`` from; defaults to ``os.environ``.
    directory : Path, optional
        ``<config>/nogat``, where the file is without ``NOGAT_CONFIG``; by default
        `config_dir`.

    Raises
    ------
    TugaError
        When the file cannot be read or an entry is not ``tool`` and ``url``.
    """
    env = os.environ if environ is None else environ
    named = env.get("NOGAT_CONFIG", "").strip()
    path = (
        Path(named).expanduser()
        if named
        else (directory or config_dir(env)) / "nogat.toml"
    )
    try:
        settings = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not named:
            return {}
        raise _unreadable(path, "FileNotFoundError") from None
    except OSError as error:
        raise _unreadable(path, type(error).__name__) from None
    except ValueError as error:  # no TOML, or no UTF-8
        raise TugaError(
            "validation_error",
            f"{path} is no TOML file: {error}",
            {"reason": "settings_malformed", "path": str(path)},
        ) from None
    nogat = settings.get("nogat", {})
    table = nogat.get("services", {}) if isinstance(nogat, dict) else {}
    if not isinstance(table, dict):
        raise _malformed(path, "nogat.services")
    return {name: _address(path, name, entry) for name, entry in table.items()}


def _address(path: Path, service: str, entry: Any) -> Address:
    if (
        not isinstance(entry, dict)
        or entry.keys() != {"tool", "url"}
        or not all(isinstance(value, str) for value in entry.values())
        or not _TOOL.fullmatch(entry["tool"])
        or not _is_base(entry["url"])
    ):
        raise _malformed(path, f"nogat.services.{service}")
    return Address(service, entry["tool"], entry["url"].rstrip("/"))


def _is_base(url: str) -> bool:
    if not _URL.fullmatch(url):
        return False
    try:
        parts = urlsplit(url)
        return bool(parts.hostname) and parts.port != 0
    except ValueError:  # a port or an IPv6 address that is none
        return False


def _unreadable(path: Path, why: str) -> TugaError:
    return TugaError(
        "io_error",
        f"the settings {path} cannot be read: {why}",
        {"reason": "settings_unreadable", "path": str(path)},
    )


def _malformed(path: Path, key: str) -> TugaError:
    # the value is not shown: a wrong address may hold a credential
    return TugaError(
        "validation_error",
        f"[{key}] in {path} is not a tool and the http(s) address of its server, "
        "without credentials or a query",
        {"reason": "malformed_services", "path": str(path), "key": key},
    )
