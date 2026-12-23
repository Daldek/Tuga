"""The layer imports the standard library only (ADR-0001)."""

from __future__ import annotations

import subprocess
import sys


def test_importing_tuga_loads_no_third_party_module() -> None:
    code = (
        "import sys; before = set(sys.modules); import tuga; "
        "print(*{n.partition('.')[0] for n in set(sys.modules) - before "
        "if 'site-packages' in (getattr(sys.modules[n], '__file__', None) or '')})"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert set(done.stdout.split()) - {"tuga"} == set()
