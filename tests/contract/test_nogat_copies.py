"""Nogat's files are copied byte for byte and installed (DEV-15.6)."""

from __future__ import annotations

import hashlib
import re
from importlib.resources import files

COPIES = files("tuga") / "schemas" / "nogat"
ROW = re.compile(
    r"^\| `(?P<file>[^`]+)` \| `[^`]+` \| `(?P<sha>[0-9a-f]{64})` \|$", re.M
)


def test_each_copy_has_the_digest_its_list_gives() -> None:
    listed = ROW.findall((COPIES / "README.md").read_text(encoding="utf-8"))
    names = {name for name, _ in listed}
    here = {p.name for p in COPIES.iterdir() if p.name != "README.md"}
    assert here == {name for name in names if "/" not in name}
    for name, digest in listed:
        data = COPIES.joinpath(name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest, name
