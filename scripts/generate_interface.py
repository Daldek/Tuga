"""Write Tuga's interface snapshot, `interface/` (Nogat AGI-4.5).

Usage: uv run scripts/generate_interface.py [--check]
`--check` writes nothing and exits 1 when the committed snapshot is stale.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

from nogat_interface import read_library, write_interface

import tuga
import tuga.client
import tuga.testing
from tuga._errors import registry

INTERFACE = Path(__file__).resolve().parent.parent / "interface"
LIBRARY = "Tuga is a library"
ABSENT = {
    "calls.json": "Tuga stores no calls of other tools",
    "catalog.json": f"{LIBRARY}: it has no command catalog",
    "cli.json": f"{LIBRARY}: it has no command line",
    "config.json": f"{LIBRARY}: a server passes it its settings",
    "mcp.json": f"{LIBRARY}: it has no MCP server",
    "openapi.json": f"{LIBRARY}: it has no server of its own",
    "routes.json": f"{LIBRARY}: it has no server of its own",
}


# What `TugaError` and the problems of the layer carry.
CODES = (
    "data_error",
    "forbidden",
    "io_error",
    "method_not_allowed",
    "missing_dependency",
    "not_found",
    "rate_limited",
    "source_unavailable",
    "unauthorized",
    "validation_error",
)


def errors() -> dict[str, Any]:
    """Return `errors.json`: each code with its registered exit code and status."""
    keys = ("code", "exit_code", "http_status")
    entries = [{key: registry()[code][key] for key in keys} for code in CODES]
    return {"schema": "tuga-errors/1", "errors": entries}


def write(directory: Path) -> None:
    """Write the snapshot of the installed package into `directory`."""
    members = {
        "library.json": read_library(tuga, "tuga", modules=(tuga.client, tuga.testing)),
        "errors.json": errors(),
    }
    write_interface(directory, members, absent=ABSENT)


def stale(directory: Path = INTERFACE) -> list[str]:
    """Return the names of the files that differ from a fresh snapshot."""
    with tempfile.TemporaryDirectory() as temporary:
        fresh = Path(temporary)
        write(fresh)
        names = {p.name for p in fresh.iterdir()} | {
            p.name for p in directory.glob("*")
        }
        return sorted(
            name for name in names if _read(fresh, name) != _read(directory, name)
        )


def _read(directory: Path, name: str) -> bytes | None:
    path = directory / name
    return path.read_bytes() if path.is_file() else None


def main() -> int:
    """Write or check the snapshot; return the exit code."""
    if "--check" not in sys.argv[1:]:
        write(INTERFACE)
        return 0
    names = stale()
    if names:
        print(
            f"interface/ is stale: {', '.join(names)}; "
            "run: uv run scripts/generate_interface.py",
            file=sys.stderr,
        )
    return 1 if names else 0


if __name__ == "__main__":
    raise SystemExit(main())
