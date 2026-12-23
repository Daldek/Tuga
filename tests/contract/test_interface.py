"""The committed interface snapshot is the package's (Nogat AGI-4.5, DEV-11.4)."""

from __future__ import annotations

import shutil
from pathlib import Path

import generate_interface


def test_the_committed_snapshot_is_fresh() -> None:
    assert generate_interface.stale() == []


def test_a_changed_or_left_over_file_is_named(tmp_path: Path) -> None:
    copy = tmp_path / "interface"
    shutil.copytree(generate_interface.INTERFACE, copy)
    (copy / "library.json").write_text("{}\n", encoding="utf-8")
    (copy / "cli.json").write_text("{}\n", encoding="utf-8")
    assert generate_interface.stale(copy) == ["cli.json", "library.json"]
