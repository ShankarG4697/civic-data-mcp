"""Async token-bucket rate limiter. Each source adapter owns one bucket."""

import asyncio
import time
from collections.abc import Awaitable, Callable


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
