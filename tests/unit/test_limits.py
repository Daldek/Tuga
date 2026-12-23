"""Limits per client on a clock of the test (AGI-6.9, AGI-6.10)."""

from __future__ import annotations

import pytest

from tuga._limits import JobLimiter, RateLimiter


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


def test_an_idle_client_is_forgotten() -> None:
    clock = Clock()
    rate = RateLimiter(5, 60, clock)
    rate.wait("gone")
    clock.now = 61
    rate.wait("here")
    assert set(rate._times) == {"here"}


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


@pytest.mark.parametrize(("limit", "window"), [(0, 60), (1, 0)])
def test_a_limit_that_serves_nobody_is_refused(limit: int, window: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(limit, window)
