"""Limits per client: requests in a window and active jobs (AGI-6.9, AGI-6.10)."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable

__all__ = ["JobLimiter", "JobSlot", "RateLimiter"]


class RateLimiter:
    """At most ``limit`` requests of a client in any ``window`` seconds.

    Kept in memory only; a client without a request in the window is forgotten.

    Parameters
    ----------
    limit : int
        Requests of one client in the window.
    window : float
        The window in seconds.
    clock : callable, optional
        A clock that never goes back, in seconds.
    """

    def __init__(
        self, limit: int, window: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if limit < 1 or window <= 0:
            raise ValueError("limit and window must be positive")
        self.limit = limit
        self.window = window
        self._clock = clock
        self._times: dict[Hashable, deque[float]] = {}
        self._swept = clock()
        self._lock = threading.Lock()

    def wait(self, client: Hashable) -> int:
        """Count a request; return 0, or the seconds to wait when it is over the limit.

        A refused request is not counted, so a client that waits is served.
        """
        with self._lock:
            now = self._clock()
            if now - self._swept >= self.window:
                self._sweep(now)
            times = self._times.setdefault(client, deque())
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= self.limit:
                return max(1, math.ceil(times[0] + self.window - now))
            times.append(now)
            return 0

    def _sweep(self, now: float) -> None:
        self._swept = now
        idle = [c for c, t in self._times.items() if now - t[-1] >= self.window]
        for client in idle:
            del self._times[client]


class JobSlot:
    """A client's place among its active jobs, given back once by `release`."""

    def __init__(self, release: Callable[[], None]) -> None:
        self._release: Callable[[], None] | None = release
        self._lock = threading.Lock()

    def release(self) -> None:
        """Give the place back when the job ended; again is without effect."""
        with self._lock:
            release, self._release = self._release, None
        if release is not None:
            release()


class JobLimiter:
    """At most ``limit`` active jobs of a client.

    Parameters
    ----------
    limit : int
        Active jobs of one client.
    """

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("limit must be positive")
        self.limit = limit
        self._active: dict[Hashable, int] = {}
        self._lock = threading.Lock()

    def start(self, client: Hashable) -> JobSlot | None:
        """Take a place for a job of the client; None when it has none left."""
        with self._lock:
            active = self._active.get(client, 0)
            if active >= self.limit:
                return None
            self._active[client] = active + 1
        return JobSlot(lambda: self._end(client))

    def _end(self, client: Hashable) -> None:
        with self._lock:
            left = self._active[client] - 1
            if left:
                self._active[client] = left
            else:
                del self._active[client]
