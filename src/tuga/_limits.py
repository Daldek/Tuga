"""Limits per client: requests in a window and active jobs (AGI-6.9, AGI-6.10)."""

from __future__ import annotations

import contextlib
import math
import threading
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable
from typing import Final, Self

__all__ = ["JobLimiter", "JobSlot", "RateLimiter"]

_CLIENTS: Final = 20_000  # of the window, about 20 MB; far above a server's real ones
_SWEEP_S: Final = 1.0  # the shortest time between two sweeps of a limiter


def _count(name: str, limit: int) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError(f"{name} must be a positive whole number")
    return limit


class RateLimiter:
    """At most ``limit`` requests of a client in any ``window`` seconds.

    `Layer` has one for all requests; a server with a limit of its own for some of
    them makes another. Its clients are in memory only: one is forgotten a window after
    its last request, a second late at most, also when no other request comes (a daemon
    thread wakes for it); beyond ``most`` clients (20 000) the one whose last request is
    the oldest goes. `wait` returns at once and may be called from an event loop and
    from threads at one time.

    Parameters
    ----------
    limit : int
        Requests of one client in the window.
    window : float
        The window in seconds.
    clock : callable, optional
        A clock that never goes back, in seconds.
    most : int, optional
        Clients kept at one time.

    Raises
    ------
    ValueError
        When a limit is no positive whole number, or the window no positive, finite
        time.
    """

    def __init__(
        self,
        limit: int,
        window: float,
        clock: Callable[[], float] = time.monotonic,
        most: int = _CLIENTS,
    ) -> None:
        self.limit = _count("request_limit", limit)
        if not (math.isfinite(window) and window > 0):
            raise ValueError("request_window must be a positive, finite time")
        self.window = window
        self._clock = clock
        self._most = _count("most", most)
        self._times: OrderedDict[Hashable, deque[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._sweeper: threading.Timer | None = None

    def wait(self, client: Hashable) -> int:
        """Count a request; return 0, or the seconds to wait when it is over the limit.

        A refused request is not counted, so a client that waits is served.

        Parameters
        ----------
        client : Hashable
            Whose request it is. Behind a `Layer` that is ``caller(scope).client``,
            which counts an IPv6 /64 network as one client.

        Returns
        -------
        int
            0 when the request may pass, else the whole seconds for ``Retry-After``,
            at least 1.
        """
        with self._lock:
            now = self._clock()
            times = self._times.setdefault(client, deque())
            self._times.move_to_end(client)  # one refused stays known too
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= self.limit:
                return max(1, math.ceil(times[0] + self.window - now))
            times.append(now)
            self._forget(now)
            if self._sweeper is None or not self._sweeper.is_alive():  # after a fork
                self._sweep_later(now)
            return 0

    def _forget(self, now: float) -> None:
        """Drop the clients at the front that are idle, or one too many."""
        while self._times:
            client, times = next(iter(self._times.items()))
            if len(self._times) <= self._most and now - times[-1] < self.window:
                return
            del self._times[client]

    def _sweep_later(self, now: float) -> None:
        """Wake a thread when the window of the client at the front ends."""
        times = next(iter(self._times.values()))
        due = max(times[-1] + self.window - now, _SWEEP_S)
        due = min(due, threading.TIMEOUT_MAX)
        sweeper = threading.Timer(due, _sweep, (weakref.ref(self),))
        sweeper.daemon = True
        # no thread starts while the interpreter ends or the system has none to give:
        # the request is served, and the next one tries again
        with contextlib.suppress(RuntimeError):
            sweeper.start()
            self._sweeper = sweeper

    def _sweep(self) -> None:
        """Forget the idle clients, and wake again while any is left."""
        with self._lock:
            self._sweeper = None
            now = self._clock()
            self._forget(now)
            if self._times:
                self._sweep_later(now)


def _sweep(limiter: weakref.ref[RateLimiter]) -> None:
    """Sweep a limiter that is still in use: the thread keeps none alive."""
    found = limiter()
    if found is not None:
        found._sweep()


class JobSlot:
    """A client's place among its active jobs, given back once.

    As a context manager it is given back at the end of the block, also when that
    fails, unless `keep` left it to the job, which then calls `release`.
    """

    def __init__(self, release: Callable[[], None], lose: Callable[[], None]) -> None:
        self._release: Callable[[], None] | None = release
        self._lose = lose
        self._kept = False
        self._lock = threading.Lock()

    def __enter__(self) -> Self:
        """Return the place."""
        return self

    def __exit__(self, *_: object) -> None:
        """Give the place back, unless the block kept it."""
        if not self._kept:
            self.release()

    def __del__(self) -> None:
        """Give back a place its job dropped without `release`."""
        if self._release is not None:
            self._lose()

    def keep(self) -> None:
        """Hold the place past the end of the block: the job started and releases it."""
        self._kept = True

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
        self.limit = _count("job_limit", limit)
        self._active: dict[Hashable, int] = {}
        self._lost: deque[Hashable] = deque()
        self._lock = threading.Lock()

    def start(self, client: Hashable) -> JobSlot | None:
        """Take a place for a job of the client; None when it has none left."""
        with self._lock:
            while self._lost:
                self._end(self._lost.popleft())
            active = self._active.get(client, 0)
            if active >= self.limit:
                return None
            self._active[client] = active + 1

        def release() -> None:
            with self._lock:
                self._end(client)

        # the garbage collector may run while this thread holds the lock: a lost place
        # is noted without it
        return JobSlot(release, lambda: self._lost.append(client))

    def _end(self, client: Hashable) -> None:
        left = self._active[client] - 1
        if left:
            self._active[client] = left
        else:
            del self._active[client]
