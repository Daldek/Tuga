"""Who a server is and whether it works: ``nogat-server/1`` and ``/health``."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any

__all__ = [
    "Check",
    "Health",
    "Service",
    "health_answer",
    "run_checks",
    "server_document",
]

_LOG = logging.getLogger(__name__)

Check = Callable[[], bool | Awaitable[bool]]


@dataclass(frozen=True, kw_only=True)
class Service:
    """A service as ``nogat-server/1`` describes it (AGI-6.7).

    A tool's own server gives its identity and what it serves; only a front, or a
    server with a page of its own, gives ``gui``, ``terms`` and ``state``.

    Attributes
    ----------
    tool : str
        The tool in lower case.
    version : str
        The version of its package.
    api : Mapping, optional
        Each major of the API it serves and its base.
    capabilities : sequence of str, optional
        What it serves, in its own words.
    ogcapi, gui : str, optional
        The landing page of its OGC API and its GUI.
    instance, terms : Mapping, optional
        The deployment as its operator describes it; the regulamin.
    attribution, terms_notice : sequence of str, optional
        The lines of the providers it serves.
    state : str, optional
        What a front found of it at its last refresh.
    """

    tool: str
    version: str
    api: Mapping[str, str] = field(default_factory=lambda: {"1": "/api/v1"})
    capabilities: Sequence[str] = ()
    ogcapi: str | None = None
    gui: str | None = None
    instance: Mapping[str, str] | None = None
    terms: Mapping[str, str] | None = None
    attribution: Sequence[str] | None = None
    terms_notice: Sequence[str] | None = None
    state: str | None = None


def server_document(
    services: Iterable[Service],
    *,
    release_set: str | None = None,
    flows: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Return the ``nogat-server/1`` document of a server or a front.

    Parameters
    ----------
    services : iterable of Service
        The one service of a tool's server; of a front every service of the
        deployment, the host's own first.
    release_set, flows : str, sequence of str, optional
        A front's: the release set of its services and the names of its flows.
    """
    document: dict[str, Any] = {
        "schema": "nogat-server/1",
        "services": [
            {
                item.name: [*value] if isinstance(value, tuple) else value
                for item in fields(service)
                if (value := getattr(service, item.name)) is not None
            }
            for service in services
        ],
    }
    if release_set is not None:
        document["release_set"] = release_set
    if flows is not None:
        document["flows"] = flows
    return document


@dataclass(frozen=True)
class Health:
    """The state of a server or of a front's host (AGI-6.11).

    Attributes
    ----------
    reason : str, optional
        What fails, a snake_case code; None while all works.
    retry_after : int, optional
        In how many seconds to ask again.
    more : Mapping, optional
        More members of the answer, such as a front's ``services``.
    """

    reason: str | None = None
    retry_after: int | None = None
    more: Mapping[str, Any] = field(default_factory=dict)


async def run_checks(checks: Mapping[str, Check]) -> Health:
    """Return the state the checks of a server's own dependencies give.

    The first that is false or raises gives its name as the reason; the exception goes
    to the server's log only.
    """
    for reason, check in checks.items():
        try:
            works = check()
            if inspect.isawaitable(works):
                works = await works
        except Exception:
            _LOG.exception("The check of %s failed", reason)
            works = False
        if not works:
            return Health(reason)
    return Health()


def health_answer(
    service: Service, health: Health
) -> tuple[int, dict[str, str], bytes]:
    """Return the status, the headers and the body of ``/health``."""
    failed = health.reason is not None
    body = {
        **health.more,
        "status": "failed" if failed else "ok",
        "app": service.tool,
        "version": service.version,
    }
    headers = {"Content-Type": "application/json", "Cache-Control": "no-store"}
    if failed:
        body["reason"] = health.reason
        if health.retry_after is not None:
            headers["Retry-After"] = str(health.retry_after)
    encoded = json.dumps(body, ensure_ascii=False).encode()
    return (503 if failed else 200), headers, encoded
