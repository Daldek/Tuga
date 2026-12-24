"""Nogat's files are copied byte for byte and installed (DEV-15.6)."""

from __future__ import annotations

import hashlib
import re
from importlib.resources import files
from pathlib import Path

ROOT = Path(__file__).parents[2]
COPIES = files("tuga") / "schemas" / "nogat"
ROW = re.compile(
    r"^\| `(?P<file>[^`]+)` \| `[^`]+` \| `(?P<sha>[0-9a-f]{64})` \|$", re.M
)


def test_each_copy_has_the_digest_its_list_gives() -> None:
    listed = ROW.findall((COPIES / "README.md").read_text(encoding="utf-8"))
    names = {name for name, _ in listed}
    here = {p.name for p in COPIES.iterdir() if p.name != "README.md"}
    folder = "src/tuga/schemas/nogat/"
    assert here == {n.removeprefix(folder) for n in names if n.startswith(folder)}
    for name, digest in listed:
        data = (ROOT / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest, name
