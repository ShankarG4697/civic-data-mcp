from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from civic_data_mcp.cache import TTLCache, fetch_cached
from civic_data_mcp.models import Reading
from civic_data_mcp.sources import UpstreamError

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
READING = Reading(
    source="fake",
    licence="L",
    licence_url="https://example.org",
    station_id="s",
    measure="m",
    unit="u",
    value=1,
    observed_at=T0,
)


class FakeClock:
    """Wall clock and monotonic clock that advance together, unless told otherwise."""

    def __init__(self) -> None:
        self.now = T0
        self.mono = 1000.0

    def advance(self, delta: timedelta) -> None:
        self.now += delta
        self.mono += delta.total_seconds()

    def cache[T](self) -> TTLCache[T]:
        return TTLCache(clock=lambda: self.now, monotonic=lambda: self.mono)

    def cache_of_readings(self) -> TTLCache[list[Reading]]:
        return self.cache()


def test_entry_reports_age_and_turns_stale_after_ttl() -> None:
    clock = FakeClock()
    cache: TTLCache[int] = clock.cache()
    assert cache.get("k") is None

    cache.set("k", 1, ttl=timedelta(minutes=5))
    clock.advance(timedelta(minutes=5))
    hit = cache.get("k")
    assert hit is not None
    assert (hit.value, hit.fetched_at, hit.age, hit.stale) == (1, T0, timedelta(minutes=5), False)

    clock.advance(timedelta(seconds=1))
    hit = cache.get("k")
    assert hit is not None and hit.stale and hit.value == 1  # kept, flagged stale


def test_wall_clock_jump_does_not_change_age() -> None:
    clock = FakeClock()
    cache: TTLCache[int] = clock.cache()
    cache.set("k", 1, ttl=timedelta(minutes=1))
    clock.now -= timedelta(hours=1)  # NTP step back; monotonic time unchanged
    hit = cache.get("k")
    assert hit is not None and hit.age == timedelta(0) and not hit.stale


class FakeSource:
    id = "fake"
    country = "XX"
    measures = frozenset({"m"})
    update_intervals: Mapping[str, timedelta] = {"m": timedelta(minutes=1)}
    notice: str | None = None
    licence = "L"
    licence_url = "https://example.org/l"

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.calls = 0
        self.fail = False
        self.result = [READING]
        self.takes = timedelta(0)  # time spent inside fetch, e.g. retries

    async def fetch(self, measure: str) -> list[Reading]:
        self.calls += 1
        self.clock.advance(self.takes)
        if self.fail:
            raise UpstreamError("down")
        return self.result


async def test_fetch_cached_uses_cache_until_update_interval_passes() -> None:
    clock = FakeClock()
    source, cache = FakeSource(clock), clock.cache_of_readings()

    await fetch_cached(cache, source, "m")
    clock.advance(timedelta(seconds=59))
    hit = await fetch_cached(cache, source, "m")
    assert source.calls == 1 and hit.age == timedelta(seconds=59)

    clock.advance(timedelta(seconds=2))
    hit = await fetch_cached(cache, source, "m")
    assert source.calls == 2 and hit.age == timedelta(0)


async def test_fetch_cached_serves_stale_entry_when_upstream_fails() -> None:
    clock = FakeClock()
    source, cache = FakeSource(clock), clock.cache_of_readings()
    await fetch_cached(cache, source, "m")

    source.fail = True
    source.takes = timedelta(seconds=30)  # failed retries take time too
    clock.advance(timedelta(minutes=10))
    hit = await fetch_cached(cache, source, "m")
    assert hit.stale and hit.value == [READING]
    assert hit.age == timedelta(minutes=10, seconds=30)  # measured after the failed fetch


async def test_fetch_cached_raises_when_upstream_fails_and_nothing_cached() -> None:
    clock = FakeClock()
    source = FakeSource(clock)
    source.fail = True
    with pytest.raises(UpstreamError):
        await fetch_cached(clock.cache_of_readings(), source, "m")


async def test_empty_result_is_cached_but_never_replaces_the_fallback() -> None:
    clock = FakeClock()
    source, cache = FakeSource(clock), clock.cache_of_readings()
    await fetch_cached(cache, source, "m")

    clock.advance(timedelta(minutes=2))
    source.result = []
    assert (await fetch_cached(cache, source, "m")).value == []
    assert (await fetch_cached(cache, source, "m")).value == []
    assert source.calls == 2  # the empty answer is cached for its TTL too

    clock.advance(timedelta(minutes=2))
    source.fail = True
    hit = await fetch_cached(cache, source, "m")
    assert hit.stale and hit.value == [READING]


async def test_unknown_measure_fails_before_fetching() -> None:
    clock = FakeClock()
    source = FakeSource(clock)
    with pytest.raises(ValueError, match="unknown measure 'other', expected one of"):
        await fetch_cached(clock.cache_of_readings(), source, "other")
    assert source.calls == 0
