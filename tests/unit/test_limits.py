"""Limits per client on a clock of the test (AGI-6.9, AGI-6.10)."""

from __future__ import annotations

import gc
import math
import time
import weakref
from typing import Any

import pytest

from tuga import RateLimiter, _limits
from tuga._limits import JobLimiter


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_request_past_the_limit_waits_for_the_oldest_to_leave() -> None:
    clock = Clock()
    rate = RateLimiter(2, 60, clock)
    assert rate.wait("a") == 0
    clock.now = 10.5
    assert rate.wait("a") == 0
    clock.now = 20
    assert rate.wait("a") == 40
    assert rate.wait("b") == 0
    clock.now = 59.9
    assert rate.wait("a") == 1
    clock.now = 60
    assert rate.wait("a") == 0
    assert rate.wait("a") == 11


def test_the_client_seen_last_longest_ago_goes_when_there_are_too_many() -> None:
    clock = Clock()
    rate = RateLimiter(1, 60, clock, most=3)
    for number, client in enumerate("abc"):
        clock.now = number
        assert rate.wait(client) == 0
    assert rate.wait("a") > 0  # over its limit, and still known for it
    assert rate.wait("d") == 0
    assert set(rate._times) == {"a", "c", "d"}
    assert rate.wait("a") > 0


def test_an_idle_client_is_forgotten() -> None:
    clock = Clock()
    rate = RateLimiter(5, 60, clock)
    rate.wait("gone")
    clock.now = 61
    rate.wait("here")
    assert set(rate._times) == {"here"}


def test_an_idle_client_is_forgotten_without_another_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_limits, "_SWEEP_S", 0.01)  # how often the thread looks
    clock = Clock()
    rate = RateLimiter(5, 0.01, clock)

    def left(expected: set[str]) -> bool:
        """Wait for the thread to leave these clients, however slow the machine is."""
        end = time.monotonic() + 30
        while time.monotonic() < end:
            with rate._lock:
                if set(rate._times) == expected:
                    return True
            time.sleep(0.01)
        return False

    rate.wait("first")
    clock.now = 0.005
    rate.wait("second")  # its window ends after the first's
    assert left({"first", "second"})
    clock.now = 0.012
    assert left({"second"})
    clock.now = 1
    assert left(set())
    assert rate._sweeper is None  # no thread is left without a client


def test_a_sweep_leaves_the_requests_of_an_active_client() -> None:
    clock = Clock()
    rate = RateLimiter(1, 600, clock)
    rate.wait("gone")
    clock.now = 300
    rate.wait("here")
    clock.now = 600
    rate._sweep()
    assert set(rate._times) == {"here"}
    assert rate.wait("here") == 300


def test_the_thread_of_a_sweep_keeps_no_limiter() -> None:
    rate = RateLimiter(1, 600)
    rate.wait("a")
    left = weakref.ref(rate)
    del rate
    gc.collect()
    assert left() is None


def test_a_job_slot_is_given_back_once() -> None:
    jobs = JobLimiter(2)
    first, second = jobs.start("a"), jobs.start("a")
    assert first is not None
    assert second is not None
    assert jobs.start("a") is None
    assert jobs.start("b") is not None
    first.release()
    first.release()
    third = jobs.start("a")
    assert third is not None
    assert jobs.start("a") is None
    second.release()
    third.release()
    assert "a" not in jobs._active


def test_a_job_that_does_not_start_gives_its_place_back() -> None:
    jobs = JobLimiter(1)
    slot = jobs.start("a")
    assert slot is not None
    with pytest.raises(OSError, match="no worker"), slot:
        raise OSError("no worker")
    slot = jobs.start("a")
    assert slot is not None
    with slot:
        slot.keep()
    assert jobs.start("a") is None
    slot.release()
    assert jobs._active == {}


def test_a_place_its_job_dropped_is_given_back() -> None:
    jobs = JobLimiter(1)
    slot = jobs.start("a")
    assert slot is not None
    slot.keep()
    del slot
    gc.collect()
    assert jobs.start("a") is not None


@pytest.mark.parametrize(
    ("limit", "window"),
    [(0, 60), (1, 0), (1, math.inf), (1, math.nan), (math.inf, 60), (1.5, 60)],
)
def test_a_limit_that_is_none_is_refused(limit: Any, window: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(limit, window)


def test_a_limiter_that_keeps_no_client_is_refused() -> None:
    with pytest.raises(ValueError, match="most"):
        RateLimiter(1, 60, most=0)


@pytest.mark.parametrize("limit", [0, math.inf, True])
def test_a_job_limit_that_is_none_is_refused(limit: Any) -> None:
    with pytest.raises(ValueError, match="job_limit"):
        JobLimiter(limit)
