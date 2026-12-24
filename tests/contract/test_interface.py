"""The committed interface snapshot is the package's (Nogat AGI-4.5, DEV-11.4)."""

from __future__ import annotations

import shutil
from pathlib import Path

import generate_interface

from tuga import _errors


def test_the_committed_snapshot_is_fresh() -> None:
    assert generate_interface.stale() == []


def test_a_changed_or_left_over_file_is_named(tmp_path: Path) -> None:
    copy = tmp_path / "interface"
    shutil.copytree(generate_interface.INTERFACE, copy)
    (copy / "library.json").write_text("{}\n", encoding="utf-8")
    (copy / "cli.json").write_text("{}\n", encoding="utf-8")
    assert generate_interface.stale(copy) == ["cli.json", "library.json"]


def test_the_snapshot_names_every_code_the_sources_use() -> None:
    package = Path(_errors.__file__).parent
    text = "".join(p.read_text(encoding="utf-8") for p in package.glob("*.py"))
    used = {code for code in _errors.registry() if f'"{code}"' in text}
    assert used == set(generate_interface.CODES)
