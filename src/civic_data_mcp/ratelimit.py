"""Minimum-interval rate limiter, one instance per upstream API."""

import asyncio
import time


class RateLimiter:
    # ponytail: fixed spacing between calls, no burst allowance; upgrade to a token bucket if an
    # API publishes burst quotas worth using.
    def __init__(self, min_interval_seconds: float) -> None:
        self._interval = min_interval_seconds
        self._last = float("-inf")
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """Block until at least `min_interval_seconds` have passed since the previous call."""
        async with self._lock:
            delay = self._last + self._interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()
