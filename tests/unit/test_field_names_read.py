"""The client hands on a document in the old and in the present names (Nogat DAT-1.1).

Tuga reads no field of the documents that pass it: what a service wrote reaches the
caller byte for byte, also from a recorded file, which is never recorded again for a
name (DAT-1.2).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tuga.client import Answer, replay

PATH = "/api/v1/handoffs/kamiennik"


def _handoff(origin: dict[str, Any], result: dict[str, Any]) -> bytes:
    document = {
        "schema": "nogat-handoff/1",
        "provenance": {"series": {"source": "imgw", **origin}},
        "result": {"command": "hydrograph generate", **result},
    }
    return json.dumps(document, ensure_ascii=False, indent=1).encode()


FORMS = {
    "old": _handoff({"station": "149180010"}, {"peak_discharge_m3s": 57.90}),
    "present": _handoff(
        {"provider": "IMGW", "station_code": "149180010"},
        {"peak_discharge_m3_per_s": 57.90},
    ),
    "both": _handoff(
        {"station": "149180010", "station_code": "149180010"},
        {"peak_discharge_m3s": 57.90, "peak_discharge_m3_per_s": 57.90},
    ),
}


@pytest.mark.parametrize("form", FORMS)
def test_a_recorded_document_reaches_the_caller_as_it_was_written(
    form: str, tmp_path: Path
) -> None:
    body = FORMS[form]
    call = {
        "method": "GET",
        "path": PATH,
        "sent": "",
        "status": 200,
        "headers": [["content-type", "application/json"]],
        "body": body.decode(),
    }
    file = tmp_path / "service.json"
    recorded = {"schema": "tuga-recorded/1", "calls": [call]}
    file.write_text(json.dumps(recorded), encoding="utf-8")

    async def ask() -> Answer:
        async with replay("hydrolog", file) as client:
            return await client.request("GET", PATH.removeprefix("/api/v1/"))

    answer = asyncio.run(ask())

    assert answer.body == body
    assert answer.json() == json.loads(body)
