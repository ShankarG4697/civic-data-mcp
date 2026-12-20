"""In-memory cache that reports each entry's fetch time, age and staleness."""

import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from civic_data_mcp.models import Reading
from civic_data_mcp.sources import Source, UpstreamError


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Cached[T]:
    value: T
    fetched_at: datetime  # wall-clock time of the fetch, for display
    age: timedelta  # time since the fetch, not since observation (see Reading.age)
    stale: bool  # older than its TTL


class TTLCache[T]:
    """Age and staleness use a monotonic clock, so system clock changes don't move them.

    Both clocks are injectable so tests can run on a fake clock.
    """

    # ponytail: per-process dict with no eviction. Expired entries are kept so they can be served,
    # flagged stale, when upstream fails. Keys are (source, measure) pairs, so it stays small.
    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = utcnow,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._monotonic = monotonic
        self._entries: dict[Hashable, tuple[T, datetime, float, timedelta]] = {}

    def get(self, key: Hashable) -> Cached[T] | None:
        """Return the entry, fresh or stale, or None if never set."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        value, fetched_at, fetched_mono, ttl = entry
        age = timedelta(seconds=self._monotonic() - fetched_mono)
        return Cached(value, fetched_at, age, stale=age > ttl)

    def set(self, key: Hashable, value: T, ttl: timedelta) -> Cached[T]:
        now = self._clock()
        self._entries[key] = (value, now, self._monotonic(), ttl)
        return Cached(value, now, timedelta(0), stale=False)


async def fetch_cached(
    cache: TTLCache[list[Reading]], source: Source, measure: str
) -> Cached[list[Reading]]:
    """Latest readings for `measure`, from cache while fresh.

    The TTL is the source's update interval for that measure. If upstream fails, the last
    non-empty result is returned with `stale=True` instead of raising, so an empty answer
    never hides real readings from the fallback.
    """
    # ponytail: concurrent misses for one key each fetch; add a per-key lock if that costs quota.
    if measure not in source.measures:  # before fetching: never spend quota on a bad request
        raise ValueError(f"unknown measure {measure!r}, expected one of {sorted(source.measures)}")
    ttl = source.update_intervals[measure]
    key = (source.id, measure)
    last_non_empty = (source.id, measure, "last-non-empty")
    hit = cache.get(key)
    if hit is not None and not hit.stale:
        return hit
    try:
        readings = await source.fetch(measure)
    except UpstreamError:
        # re-read rather than reuse `hit`: retries may have taken a while
        fallback = cache.get(last_non_empty) or cache.get(key)
        if fallback is not None:
            return fallback
        raise
    if readings:
        cache.set(last_non_empty, readings, ttl)
    return cache.set(key, readings, ttl)
