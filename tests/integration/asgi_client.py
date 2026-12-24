"""An app of the tests and one request to it, as an ASGI server sends it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from tuga import ClientKeys, JobSlot, Layer, Service, absolute_link, caller

OLD, NEW, TOOL = "a" * 64, "b" * 64, "c" * 64
CLIENTS = ClientKeys.parse(
    [f"latarnik {OLD}", f"latarnik {NEW}", f"meteorolog {TOOL}"], Path("test.key")
)
SERVICE = Service(tool="gamma", version="1.2.3", capabilities=("series",))

Answer = tuple[int, dict[str, str], dict[str, Any]]


class App:
    """Answers 200 and keeps the scopes it got.

    `/api/v1/jobs` starts a job, `/ogcapi/` names itself by an absolute link.
    """

    def __init__(self) -> None:
        self.scopes: list[Any] = []
        self.jobs: list[JobSlot] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.scopes.append(scope)
        body = {}
        if scope["type"] == "http" and scope["path"] == "/api/v1/jobs":
            who = caller(scope)
            slot = who.start_job()
            if slot is None:
                await who.job_limit_reached(scope)(scope, receive, send)
                return
            self.jobs.append(slot)
        if scope["type"] == "http" and scope["path"].endswith("/ogcapi/"):
            body = {"href": absolute_link(scope, "/ogcapi/")}
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": json.dumps(body).encode()})


def layer_of(app: App, **settings: Any) -> Layer:
    hosts = ["gamma.example", "h"]
    return Layer(app, service=SERVICE, **{"hosts": hosts, **settings})


def ask(
    layer: Layer,
    path: str = "/api/v1/data",
    *,
    method: str = "GET",
    key: str | None = None,
    address: str | None = "192.0.2.1",
    sent: Any = (),
    more: Any = None,
    **headers: Any,
) -> Answer:
    """Send a request with `headers`, those `sent` may repeat, and scope's `more`."""
    pairs = [(n.replace("_", "-"), v) for n, v in headers.items()] + [*sent]
    if key is not None:
        pairs.append(("authorization", f"Bearer {key}"))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "scheme": "http",
        "client": address and (address, 5),
        "headers": [(n.encode(), v.encode("latin-1")) for n, v in pairs],
        **(more or {}),
    }
    got: list[Any] = []

    async def receive() -> Any:
        return {"type": "http.request", "body": b""}

    async def send(message: Any) -> None:
        got.append(message)

    asyncio.run(layer(scope, receive, send))
    answered = {n.decode(): v.decode() for n, v in got[0]["headers"]}
    return got[0]["status"], answered, json.loads(got[1]["body"] or b"{}")
