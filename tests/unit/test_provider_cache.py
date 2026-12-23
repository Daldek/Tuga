"""The cache of providers' answers: one run, bounded age, declared sources (AGI-6.8)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from tuga import NEVER, ClientKeys, Layer, Provided, ProviderCache, Service

DAY = 86_400.0


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class Provider:
    """Counts what it is asked; each answer is its number, or what `fails` says."""

    def __init__(self) -> None:
        self.asked = 0
        self.fails: Exception | str | None = None
        self.gate: asyncio.Event | None = None

    async def __call__(self) -> str:
        self.asked += 1
        number = self.asked
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.fails, Exception):
            raise self.fails
        return self.fails or f"ok {number}"


def _cache(clock: Clock, **settings: Any) -> ProviderCache[str]:
    sources = {"day": DAY, "minute": 60.0, "tiles": NEVER}
    return ProviderCache(
        sources, is_ok=lambda a: a.startswith("ok"), clock=clock, **settings
    )


def _run[T](main: Coroutine[Any, Any, T]) -> T:
    async def bounded() -> T:
        async with asyncio.timeout(10):
            return await main

    return asyncio.run(bounded())


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# --- an answer per key ----------------------------------------------------------------


def test_a_kept_answer_serves_until_its_source_ends_it() -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def main() -> list[Provided[str]]:
        got = [await cache.get("day", "rain", {"a": 1, "b": 2}, ask)]
        clock.now += DAY - 1
        got.append(await cache.get("day", "rain", {"b": 2, "a": 1}, ask))
        clock.now += 1
        got.append(await cache.get("day", "rain", {"a": 1, "b": 2}, ask))
        return got

    first, kept, again = _run(main())
    assert (first.value, first.age, first.remaining) == ("ok 1", 0, DAY)
    assert (kept.value, kept.age, kept.remaining) == ("ok 1", DAY - 1, 1)
    assert kept.fetched_at == first.fetched_at
    assert (again.value, again.age) == ("ok 2", 0)


def test_another_source_command_or_option_is_another_answer() -> None:
    ask = Provider()
    cache = _cache(Clock())

    async def main() -> None:
        await cache.get("day", "rain", {"p": 1}, ask)
        await cache.get("day", "rain", {"p": True}, ask)
        await cache.get("day", "snow", {"p": 1}, ask)
        await cache.get("minute", "rain", {"p": 1}, ask)

    _run(main())
    assert ask.asked == 4


def test_requests_at_one_time_make_one_run_though_the_first_goes_away() -> None:
    ask = Provider()
    cache = _cache(Clock())

    async def main() -> list[str]:
        ask.gate = asyncio.Event()
        first, *others = [
            asyncio.create_task(cache.get("day", "rain", {}, ask)) for _ in range(3)
        ]
        await _settle()
        first.cancel()
        await _settle()
        ask.gate.set()
        return [(await other).value for other in others]

    assert _run(main()) == ["ok 1", "ok 1"]
    assert ask.asked == 1


def test_a_run_nobody_waits_for_is_kept() -> None:
    ask = Provider()
    cache = _cache(Clock())

    async def main() -> str:
        ask.gate = asyncio.Event()
        only = asyncio.create_task(cache.get("day", "rain", {}, ask))
        await _settle()
        only.cancel()
        ask.gate.set()
        await _settle()
        return (await cache.get("day", "rain", {}, ask)).value

    assert _run(main()) == "ok 1"


def test_an_error_reaches_every_waiter_and_is_not_kept() -> None:
    ask = Provider()
    cache = _cache(Clock())

    async def main() -> None:
        ask.fails = OSError("down")
        got = await asyncio.gather(
            *(cache.get("day", "rain", {}, ask) for _ in range(2)),
            return_exceptions=True,
        )
        assert [type(answer) for answer in got] == [OSError, OSError]
        assert ask.asked == 1
        ask.fails = "failed"
        refused = await cache.get("day", "rain", {}, ask)
        assert (refused.value, refused.remaining) == ("failed", 0)
        ask.fails = None
        assert (await cache.get("day", "rain", {}, ask)).value == "ok 3"

    _run(main())


def test_the_least_recently_used_answer_goes_first() -> None:
    ask = Provider()
    cache = _cache(Clock(), size=2)

    async def main() -> list[str]:
        for n in (1, 2, 1, 3):
            await cache.get("day", "rain", {"n": n}, ask)
        return [
            (await cache.get("day", "rain", {"n": n}, ask)).value for n in (1, 3, 2)
        ]

    assert _run(main()) == ["ok 1", "ok 3", "ok 4"]


def test_an_answer_past_its_time_leaves_the_memory() -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def main() -> None:
        await cache.get("minute", "rain", {}, ask)
        clock.now += 60
        await cache.get("day", "rain", {}, ask)

    _run(main())
    assert [entry.value for entry in cache._kept.values()] == ["ok 2"]


# --- what a source's terms allow ------------------------------------------------------


@pytest.mark.parametrize(
    "source", ["tiles", "undeclared", ("day", "tiles"), ("undeclared", "day"), ()]
)
@pytest.mark.parametrize("form", ["get", "snapshot"])
def test_a_forbidden_or_undeclared_source_is_never_kept(source: Any, form: str) -> None:
    ask = Provider()
    cache = _cache(Clock())
    assert cache.keeps(*((source,) if isinstance(source, str) else source)) == 0

    async def call() -> Provided[str]:
        if form == "get":
            return await cache.get(source, "map", {}, ask)
        return await cache.snapshot(source, "map", {}, ask, refresh=600)

    async def main() -> list[Provided[str]]:
        return [await call(), *await asyncio.gather(call(), call())]

    got = _run(main())
    assert sorted(answer.value for answer in got) == ["ok 1", "ok 2", "ok 3"]
    assert {answer.remaining for answer in got} == {0}
    assert not cache._kept
    assert not cache._failed


def test_an_answer_of_two_sources_lasts_as_the_stricter_allows() -> None:
    cache = _cache(Clock())
    assert cache.keeps("day", "minute") == 60
    kept = _run(cache.get(("day", "minute"), "rain", {}, Provider()))
    assert kept.remaining == 60


@pytest.mark.parametrize("seconds", [-1, math.inf, math.nan])
def test_a_declaration_is_a_bounded_time(seconds: float) -> None:
    with pytest.raises(ValueError, match="tiles"):
        ProviderCache({"tiles": seconds}, is_ok=bool)


# --- a snapshot of a source's whole answer --------------------------------------------


def _snapshot(cache: ProviderCache[str], ask: Provider) -> Any:
    return cache.snapshot("day", "current", {}, ask, refresh=600, retry=60)


def test_a_snapshot_is_refreshed_once_behind_its_requests() -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def main() -> None:
        first = await asyncio.gather(*(_snapshot(cache, ask) for _ in range(3)))
        assert {answer.value for answer in first} == {"ok 1"}
        assert first[0].remaining == 600
        clock.now += 600
        ask.gate = asyncio.Event()
        stale = await asyncio.gather(*(_snapshot(cache, ask) for _ in range(3)))
        await _settle()
        stale.append(await _snapshot(cache, ask))
        assert {(a.value, a.age, a.remaining) for a in stale} == {("ok 1", 600, 0)}
        assert ask.asked == 2
        ask.gate.set()
        await _settle()
        assert (await _snapshot(cache, ask)).value == "ok 2"
        assert ask.asked == 2

    _run(main())


def test_a_failed_refresh_keeps_the_last_answer_and_waits_to_ask_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def main() -> None:
        await _snapshot(cache, ask)
        clock.now += 600
        ask.fails = OSError("down")
        for _ in range(3):
            assert (await _snapshot(cache, ask)).value == "ok 1"
            await _settle()
        assert ask.asked == 2
        clock.now += 60
        ask.fails = None
        await _snapshot(cache, ask)
        await _settle()
        assert (await _snapshot(cache, ask)).value == "ok 3"

    with caplog.at_level(logging.WARNING, logger="tuga"):
        _run(main())
    assert [record.message for record in caplog.records] == [
        "The refresh of current (day) failed"
    ]


@pytest.mark.parametrize("fails", [OSError("down"), "failed"])
def test_a_source_that_never_answered_is_not_asked_by_every_request(
    fails: Exception | str,
) -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def outcome() -> str:
        try:
            return str((await _snapshot(cache, ask)).value)
        except OSError as error:
            return str(error)

    async def main() -> None:
        ask.fails = fails
        assert {await outcome() for _ in range(3)} == {str(fails)}
        assert ask.asked == 1
        clock.now += 60
        ask.fails = None
        assert await outcome() == "ok 2"

    _run(main())


def test_a_snapshot_is_never_older_than_its_source_allows() -> None:
    clock, ask = Clock(), Provider()
    cache = _cache(clock)

    async def main() -> None:
        def snapshot() -> Any:
            return cache.snapshot("minute", "current", {}, ask, refresh=30)

        await snapshot()
        clock.now += 60
        assert (await snapshot()).value == "ok 2"  # waited for, not served old
        clock.now += 59
        ask.fails = OSError("down")
        assert (await snapshot()).value == "ok 2"
        await _settle()
        clock.now += 1
        with pytest.raises(OSError, match="down"):
            await snapshot()

    _run(main())


@pytest.mark.parametrize("times", [{"refresh": 0}, {"refresh": 1, "retry": 0}])
def test_a_snapshot_asked_for_at_every_request_is_refused(times: Any) -> None:
    ask = Provider()
    with pytest.raises(ValueError, match="positive"):
        _run(_cache(Clock()).snapshot("day", "current", {}, ask, **times))
    assert ask.asked == 0


# --- every server mode ----------------------------------------------------------------


def test_a_private_and_a_public_server_answer_from_the_same_cache() -> None:
    ask = Provider()
    cache = _cache(Clock())
    key = "a" * 64

    async def app(scope: Any, receive: Any, send: Any) -> None:
        answer = await cache.get("day", "rain", {}, ask)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send(
            {"type": "http.response.body", "body": json.dumps(answer.value).encode()}
        )

    service = Service(tool="gamma", version="1")
    clients = ClientKeys.parse([f"latarnik {key}"], Path("test.key"))
    private = Layer(app, service=service)
    public = Layer(app, service=service, clients=clients)

    async def asked(layer: Layer, headers: Any) -> bytes:
        sent: list[Any] = []

        async def send(message: Any) -> None:
            sent.append(message)

        async def receive() -> Any:
            return {"type": "http.request", "body": b""}

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/rain",
            "client": ("127.0.0.1", 1),
            "headers": headers,
        }
        await layer(scope, receive, send)
        return bytes(sent[1]["body"])

    async def main() -> list[bytes]:
        bearer = [(b"authorization", f"Bearer {key}".encode())]
        return [await asked(private, []), await asked(public, bearer)]

    assert _run(main()) == [b'"ok 1"', b'"ok 1"']
    assert ask.asked == 1
