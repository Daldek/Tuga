"""The cache of providers' answers in a tool's server (AGI-6.8).

A command that uses the network asks a provider for its data. No server mode asks once
per request of a client: the tool answers from this cache and runs its own connector on
a miss. The tool declares for each source how long its terms let an answer be kept;
without a declaration, or with `NEVER`, nothing of it is kept or shared.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final

__all__ = ["NEVER", "Provided", "ProviderCache"]

NEVER: Final = 0.0
"""The declaration of a source whose answers may not be kept."""

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Provided[T]:
    """An answer of a provider and its time, kept or just fetched.

    Attributes
    ----------
    value : T
        The answer, the same object for every request it serves: never changed.
    fetched_at : datetime
        When the provider was asked, in UTC.
    age : float
        The seconds since then (``Age``).
    remaining : float
        The seconds it is still served without the provider being asked (``max-age``);
        0 for one that is not kept, which no other cache may keep either.
    """

    value: T
    fetched_at: datetime
    age: float
    remaining: float


@dataclass(frozen=True)
class _Entry[T]:
    value: T
    fetched_at: datetime
    asked: float
    until: float  # by the source's declaration; `asked` for one that is not kept


@dataclass(frozen=True)
class _Failure[T]:
    outcome: Exception | _Entry[T]
    until: float


class ProviderCache[T]:
    """Providers' answers in memory, each no longer than its source's terms allow.

    One cache serves every mode of a server, with a key file and without. It asks no
    provider itself: each call brings the tool's own way to ask. Use it in one event
    loop; a connector that blocks runs in ``asyncio.to_thread``.

    Parameters
    ----------
    sources : Mapping of str to float
        For each source the seconds its answers may be kept, or `NEVER`. An answer made
        from several sources is kept as long as the strictest allows.
    is_ok : callable
        Whether an answer is a success; no other is kept.
    size : int, optional
        The most answers kept; the least recently used goes first.
    clock : callable, optional
        A clock that never goes back, in seconds.
    """

    def __init__(
        self,
        sources: Mapping[str, float],
        *,
        is_ok: Callable[[T], bool],
        size: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        for source, seconds in sources.items():
            if not (math.isfinite(seconds) and seconds >= 0):
                raise ValueError(f"{source}: the seconds are not a finite number")
        if size < 1:
            raise ValueError("size must be positive")
        self._sources = dict(sources)
        self._is_ok = is_ok
        self._size = size
        self._clock = clock
        self._kept: OrderedDict[str, _Entry[T]] = OrderedDict()
        self._failed: dict[str, _Failure[T]] = {}
        self._running: dict[str, asyncio.Task[_Entry[T]]] = {}

    def keeps(self, *sources: str) -> float:
        """Return the seconds an answer made from these sources is kept; 0 for never.

        A command for which it is 0 asks its provider at every request, so its tool
        serves it to its operator only (``rest.key``, AGI-6.8).
        """
        if not sources:
            return NEVER
        return min(self._sources.get(source, NEVER) for source in sources)

    async def get(
        self,
        source: str | tuple[str, ...],
        command: str,
        options: Mapping[str, Any],
        run: Callable[[], Awaitable[T]],
    ) -> Provided[T]:
        """Return the answer of a command, asking its provider when none is kept.

        Requests of one command and options at one time wait for one run, which ends
        and is kept though its clients go away. An error reaches each of them and is
        not kept.

        Parameters
        ----------
        source : str or tuple of str
            The source, or every source, the answer is made from.
        command : str
            The command's name.
        options : Mapping
            Its normalized options, as JSON has them.
        run : callable
            Runs the command, which asks the provider.
        """
        kept = self.keeps(*_all(source))
        if not kept:
            return self._provided(await self._ask(run, kept), NEVER)
        key = _key("get", source, command, options)
        entry = self._alive(key)
        if entry is None:
            entry = await asyncio.shield(self._once(key, run, kept))
        return self._provided(entry, kept)

    async def snapshot(
        self,
        source: str | tuple[str, ...],
        command: str,
        options: Mapping[str, Any],
        run: Callable[[], Awaitable[T]],
        *,
        refresh: float,
        retry: float = 60,
    ) -> Provided[T]:
        """Return a source's whole answer, which the tool narrows to each request.

        One older than `refresh` is served while a single run in the background takes
        its place, but never past its source's declaration. Nothing runs without a
        request. After a failure the provider is not asked again for `retry`; without
        an answer to serve, a request then gets that failure.

        Parameters
        ----------
        source, command, run
            As in `get`.
        options : Mapping
            The options of the whole answer, never those of one request.
        refresh : float
            The seconds an answer is served without being asked for again.
        retry : float, optional
            The seconds between a failure and the next run.
        """
        if refresh <= 0 or retry <= 0:
            raise ValueError("refresh and retry must be positive")
        kept = self.keeps(*_all(source))
        if not kept:
            return self._provided(await self._ask(run, kept), NEVER)
        key = _key("snapshot", source, command, options)
        entry = self._alive(key)
        if entry is None or self._clock() - entry.asked >= refresh:
            failure = self._failure(key)
            if failure is None:
                behind = (
                    None if entry is None else f"{command} ({', '.join(_all(source))})"
                )
                task = self._once(key, run, kept, retry=retry, behind=behind)
                if entry is None:
                    entry = await asyncio.shield(task)
            elif entry is None:
                if isinstance(failure, Exception):
                    raise failure.with_traceback(None)
                entry = failure
        return self._provided(entry, min(refresh, kept))

    def _provided(self, entry: _Entry[T], served: float) -> Provided[T]:
        now = self._clock()
        until = min(entry.asked + served, entry.until)
        return Provided(
            entry.value,
            entry.fetched_at,
            max(0.0, now - entry.asked),
            max(0.0, until - now),
        )

    def _alive(self, key: str) -> _Entry[T] | None:
        """Return a kept answer that its source still lets the server use."""
        entry = self._kept.get(key)
        if entry is None:
            return None
        if self._clock() >= entry.until:
            del self._kept[key]
            return None
        self._kept.move_to_end(key)
        return entry

    def _failure(self, key: str) -> Exception | _Entry[T] | None:
        failure = self._failed.get(key)
        if failure is None or self._clock() >= failure.until:
            return None
        return failure.outcome

    def _once(
        self,
        key: str,
        run: Callable[[], Awaitable[T]],
        kept: float,
        *,
        retry: float = 0,
        behind: str | None = None,
    ) -> asyncio.Task[_Entry[T]]:
        """Return the one run of a key: that under way, or a new one."""
        task = self._running.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key, run, kept, retry, behind))
            self._running[key] = task
            task.add_done_callback(partial(self._ended, key))
        return task

    def _ended(self, key: str, task: asyncio.Task[_Entry[T]]) -> None:
        del self._running[key]
        if not task.cancelled():
            task.exception()  # seen, though every client may have gone away

    async def _fetch(
        self,
        key: str,
        run: Callable[[], Awaitable[T]],
        kept: float,
        retry: float,
        behind: str | None,
    ) -> _Entry[T]:
        try:
            entry = await self._ask(run, kept)
        except Exception as error:
            self._fail(key, error, retry)
            if behind is not None:  # no request waits for it
                _LOG.warning("The refresh of %s failed", behind, exc_info=True)
            raise
        if entry.until > entry.asked:
            self._failed.pop(key, None)
            self._keep(key, entry)
        else:
            self._fail(key, entry, retry)
        return entry

    def _keep(self, key: str, entry: _Entry[T]) -> None:
        now = self._clock()
        for old in [k for k, e in self._kept.items() if now >= e.until]:
            del self._kept[old]
        self._kept[key] = entry
        self._kept.move_to_end(key)
        while len(self._kept) > self._size:
            self._kept.popitem(last=False)

    def _fail(self, key: str, outcome: Exception | _Entry[T], retry: float) -> None:
        if not retry:
            return
        now = self._clock()
        for old in [k for k, f in self._failed.items() if now >= f.until]:
            del self._failed[old]
        self._failed[key] = _Failure(outcome, now + retry)

    async def _ask(self, run: Callable[[], Awaitable[T]], kept: float) -> _Entry[T]:
        asked, fetched_at = self._clock(), datetime.now(UTC)
        value = await run()
        until = asked + (kept if self._is_ok(value) else NEVER)
        return _Entry(value, fetched_at, asked, until)


def _all(source: str | tuple[str, ...]) -> tuple[str, ...]:
    return (source,) if isinstance(source, str) else source


def _key(
    form: str, source: str | tuple[str, ...], command: str, options: Mapping[str, Any]
) -> str:
    return json.dumps(
        [form, _all(source), command, options], sort_keys=True, allow_nan=False
    )
