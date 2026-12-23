"""The layer imports the standard library only (ADR-0001)."""

from __future__ import annotations

import subprocess
import sys


def test_importing_tuga_loads_no_third_party_module() -> None:
    code = (
        "import sys; before = set(sys.modules); import tuga; "
        "print(*{m.partition('.')[0] for m in set(sys.modules) - before})"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    foreign = set(done.stdout.split()) - set(sys.stdlib_module_names) - {"tuga"}
    assert foreign == set()
