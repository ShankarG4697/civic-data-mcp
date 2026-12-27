"""Async rate limiters. Each source adapter owns one."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Protocol


class Limiter(Protocol):
    async def acquire(self) -> None:
        """Wait until a call is allowed, then count it."""
        ...


class TokenBucket:
    """Holds up to `capacity` tokens, refilled continuously at `refill_per_second`.

    Over any window of `t` seconds it allows at most `capacity + refill_per_second * t` calls.
    `clock` and `sleep` are injectable so tests run on a fake clock.
    """

    def __init__(
        self,
        capacity: float,
        refill_per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if capacity < 1 or refill_per_second <= 0:
            raise ValueError("capacity must be >= 1 and refill_per_second > 0")
        self._capacity = capacity
        self._rate = refill_per_second
        self._clock = clock
        self._sleep = sleep
        self._tokens = capacity
        self._updated = clock()
        self._lock = asyncio.Lock()  # callers queue in arrival order

    async def acquire(self) -> None:
        """Wait until a token is available, then take it."""
        async with self._lock:
            while True:
                now = self._clock()
                self._tokens = min(
                    self._capacity, self._tokens + (now - self._updated) * self._rate
                )
                self._updated = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await self._sleep((1 - self._tokens) / self._rate)


class SlidingWindow:
    """Sliding-window limiter: at most `max_calls` calls in any `window` seconds.

    Unlike TokenBucket, a burst cannot be followed at once by refilled tokens: the next call waits
    until the oldest call in the window is `window` seconds old.
    `clock` and `sleep` are injectable so tests run on a fake clock.
    """

    def __init__(
        self,
        max_calls: int,
        window: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_calls < 1 or window <= 0:
            raise ValueError("max_calls must be >= 1 and window > 0")
        self._max = max_calls
        self._window = window
        self._clock = clock
        self._sleep = sleep
        self._expiries: deque[float] = deque()  # when each call in the window leaves it
        self._lock = asyncio.Lock()  # callers queue in arrival order

    async def acquire(self) -> None:
        """Wait until fewer than `max_calls` calls started in the last `window` s, then count."""
        async with self._lock:
            while True:
                now = self._clock()
                # One stored number for both the check and the sleep, so float rounding can't
                # leave a call in the window after a sleep that was meant to clear it.
                while self._expiries and self._expiries[0] <= now:
                    self._expiries.popleft()
                if len(self._expiries) < self._max:
                    self._expiries.append(now + self._window)
                    return
                await self._sleep(self._expiries[0] - now)
