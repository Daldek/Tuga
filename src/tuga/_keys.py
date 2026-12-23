"""Key files: a server's credentials and the keys of its clients (DEV-13.1, AGI-6.13).

A credential ``<name>`` of the tool ``<tool>`` is read from its fixed file,
``<config>/nogat/keys/<tool>-<name>.key``, and only without that file from the file the
variable ``<TOOL>_<NAME>_KEY_FILE`` names. The variable ``<TOOL>_<NAME>_KEY``, which
would hold the value itself, stops the start. A file that is there but cannot be used
stops it too: a server never serves without the check its operator asked for.
"""

from __future__ import annotations

import hmac
import os
import re
import stat
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tuga._errors import TugaError

__all__ = ["Client", "ClientKeys", "client_keys", "config_dir", "credential"]

_CLIENT = re.compile(r"^[a-z][a-z0-9-]*$")
_KEY = re.compile(r"^[0-9a-f]{64}$")
_KEYS_PER_CLIENT = 2  # the key in use and the one that replaces it


def config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return ``<config>/nogat``, the user configuration directory of the ecosystem.

    The same directory as ``platformdirs.user_config_path("nogat")``, which every tool
    uses, without that dependency (ADR-0001).

    Parameters
    ----------
    environ : Mapping, optional
        Environment to read; defaults to ``os.environ``.
    """
    env = os.environ if environ is None else environ
    if sys.platform == "win32":
        local = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local) / "nogat" / "nogat"
    base = Path(env.get("XDG_CONFIG_HOME", ""))
    if not base.is_absolute():  # a relative one is ignored (XDG base directories)
        mac = sys.platform == "darwin"
        base = Path.home() / ("Library/Application Support" if mac else ".config")
    return base / "nogat"


def _read(
    tool: str,
    name: str,
    environ: Mapping[str, str] | None,
    directory: Path | None,
    variable: str | None = None,
) -> tuple[Path, str] | None:
    """Return the file a credential comes from and its text; None without one."""
    env = os.environ if environ is None else environ
    variable = variable or f"{tool}_{name}_KEY".upper().replace("-", "_")
    fixed = (directory or config_dir(env)) / "keys" / f"{tool}-{name}.key"
    if env.get(variable, "").strip():
        raise TugaError(
            "validation_error",
            f"{variable} holds a credential's value: keep it in {fixed} or in the "
            f"file {variable}_FILE names, and unset {variable}",
            {"reason": "credential_in_environment", "variable": variable},
        )
    named = env.get(f"{variable}_FILE", "").strip()
    path = fixed
    try:
        if not _present(fixed):
            if not named:
                return None
            path = Path(named).expanduser()
        mode = path.stat().st_mode
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise TugaError(
            "io_error",
            f"the key file {path} cannot be read: {type(error).__name__}",
            {"reason": "key_file_unreadable", "path": str(path)},
        ) from None  # a decoding error carries the file's bytes
    if os.name == "posix" and mode & (stat.S_IRWXO | stat.S_IWGRP):
        raise TugaError(
            "io_error",
            f"the key file {path} is open to others: set its mode to 0600",
            {"reason": "key_file_open", "path": str(path)},
        )
    if not text.strip():
        raise _malformed(path, "is empty")
    return path, text


def _present(path: Path) -> bool:
    """Whether a file is there, readable or not; `Path.exists` hides a refusal."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _malformed(path: Path, what: str, line: int | None = None) -> TugaError:
    details: dict[str, object] = {"reason": "key_file_malformed", "path": str(path)}
    if line is not None:
        details["line"] = line
    where = f"the key file {path}" + (f", line {line}," if line is not None else "")
    return TugaError("data_error", f"{where} {what}", details)


def credential(
    tool: str,
    name: str,
    *,
    variable: str | None = None,
    environ: Mapping[str, str] | None = None,
    directory: Path | None = None,
) -> str | None:
    """Return a credential of one value, such as a server's run key; None without one.

    Parameters
    ----------
    tool : str
        The tool in lower case.
    name : str
        The credential's name, as in its file ``<tool>-<name>.key``: ``api`` for the
        run key.
    variable : str, optional
        The credential's variable where it is not ``<TOOL>_<NAME>_KEY``; the one that
        names another file is this with ``_FILE``.
    environ : Mapping, optional
        Environment to read; defaults to ``os.environ``.
    directory : Path, optional
        ``<config>/nogat`` of this server; by default :func:`config_dir`.

    Raises
    ------
    TugaError
        When the value stands in the environment or the file cannot be used.
    """
    found = _read(tool, name, environ, directory, variable)
    if found is None:
        return None
    path, text = found
    lines = text.split()
    if len(lines) != 1:
        raise _malformed(path, "holds more than one value")
    return lines[0]


@dataclass(frozen=True)
class Client:
    """A client of a server: the name its key has and which of its keys it used.

    Each key is one client of its own (AGI-6.9): while a client changes its key, the
    old and the new one are counted apart.
    """

    name: str
    key: int = 0


@dataclass(frozen=True)
class ClientKeys:
    """The keys of a server's clients, in the order of their file.

    Its ``repr`` names the clients only.
    """

    _entries: tuple[tuple[str, bytes], ...] = field(repr=False)
    names: tuple[str, ...] = ()

    @classmethod
    def parse(cls, lines: Iterable[str], path: Path) -> ClientKeys:
        """Read the lines ``<client> <key>``; raise `TugaError` naming a bad line."""
        entries: list[tuple[str, bytes]] = []
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            words = line.split()
            if len(words) != 2 or not _CLIENT.match(words[0]):
                raise _malformed(path, "is not a client's name and its key", number)
            name, key = words
            if not _KEY.match(key):
                raise _malformed(
                    path, "has no key of 64 lower-case hexadecimal digits", number
                )
            if any(key.encode() == known for _, known in entries):
                raise _malformed(path, "repeats the key of another line", number)
            if sum(name == known for known, _ in entries) == _KEYS_PER_CLIENT:
                raise _malformed(path, "is a third key of one client", number)
            entries.append((name, key.encode()))
        return cls(tuple(entries), tuple(dict.fromkeys(name for name, _ in entries)))

    def client_of(self, key: str) -> Client | None:
        """Return the client a key belongs to, in the same time for every key."""
        given = key.encode("utf-8", "surrogateescape")
        found: Client | None = None
        seen: dict[str, int] = {}
        for name, known in self._entries:
            nth = seen.get(name, 0)
            seen[name] = nth + 1
            if hmac.compare_digest(given, known):
                found = Client(name, nth)
        return found

    def key_of(self, name: str) -> str | None:
        """Return the key a client sends: that of the last line naming it."""
        keys = [key for known, key in self._entries if known == name]
        return keys[-1].decode() if keys else None


def client_keys(
    tool: str,
    *,
    environ: Mapping[str, str] | None = None,
    directory: Path | None = None,
) -> ClientKeys | None:
    """Return the keys of a server's clients; None when it has no key file.

    Parameters
    ----------
    tool : str
        The serving tool in lower case: the file is ``keys/<tool>-front.key``, else
        the one ``<TOOL>_FRONT_KEY_FILE`` names.
    environ : Mapping, optional
        Environment to read; defaults to ``os.environ``.
    directory : Path, optional
        ``<config>/nogat`` of this server; by default :func:`config_dir`.

    Raises
    ------
    TugaError
        When a key stands in the environment or the file cannot be used.
    """
    found = _read(tool, "front", environ, directory)
    if found is None:
        return None
    path, text = found
    return ClientKeys.parse(text.splitlines(), path)
