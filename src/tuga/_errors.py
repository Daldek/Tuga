"""The errors Tuga raises and the codes of Nogat's registry it uses (ERR §2)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Any

__all__ = ["TugaError", "registry"]


class TugaError(Exception):
    """A server cannot start as it is set up, or a service does not answer.

    Its message and details name files, variables and lines, never a key.

    Parameters
    ----------
    code : str
        A code of Nogat's error registry.
    message : str
        What is wrong.
    details : Mapping, optional
        The details of the error document, with ``reason``.
    """

    def __init__(
        self, code: str, message: str, details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@cache
def registry() -> dict[str, dict[str, Any]]:
    """Return the entries of Nogat's error registry by their code."""
    path = files("tuga") / "schemas" / "nogat" / "error_registry.json"
    entries = json.loads(path.read_text(encoding="utf-8"))["errors"]
    return {entry["code"]: entry for entry in entries}
