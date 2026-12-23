"""Write Tuga's interface snapshot, `interface/` (Nogat AGI-4.5).

Usage: uv run scripts/generate_interface.py [--check]
`--check` writes nothing and exits 1 when the committed snapshot is stale.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from nogat_interface import read_library, write_interface

import tuga

INTERFACE = Path(__file__).resolve().parent.parent / "interface"
LIBRARY = "Tuga is a library"
ABSENT = {
    "calls.json": "Tuga stores no calls of other tools",
    "catalog.json": f"{LIBRARY}: it has no command catalog",
    "cli.json": f"{LIBRARY}: it has no command line",
    "config.json": f"{LIBRARY}: a server passes it its settings",
    "errors.json": "Tuga raises no error of the registry yet",
    "mcp.json": f"{LIBRARY}: it has no MCP server",
    "openapi.json": f"{LIBRARY}: it has no server of its own",
    "routes.json": f"{LIBRARY}: it has no server of its own",
}


def write(directory: Path) -> None:
    """Write the snapshot of the installed package into `directory`."""
    write_interface(
        directory, {"library.json": read_library(tuga, "tuga")}, absent=ABSENT
    )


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
