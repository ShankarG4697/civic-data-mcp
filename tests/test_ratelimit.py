import asyncio
import time

import pytest

from civic_data_mcp.ratelimit import SlidingWindow, TokenBucket


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def bucket(clock: FakeClock, capacity: float, rate: float) -> TokenBucket:
    return TokenBucket(capacity, rate, clock=clock, sleep=clock.sleep)


async def test_burst_up_to_capacity_then_waits_for_refill() -> None:
    clock = FakeClock()
    b = bucket(clock, capacity=3, rate=1.0)
    times = []
    for _ in range(5):
        await b.acquire()
        times.append(clock.now)
    assert times == pytest.approx([0, 0, 0, 1, 2])


async def test_idle_time_refills_but_never_beyond_capacity() -> None:
    clock = FakeClock()
    b = bucket(clock, capacity=2, rate=1.0)
    await b.acquire()
    await b.acquire()
    clock.now += 100  # long idle
    for _ in range(2):
        await b.acquire()
    assert clock.now == 100  # two tokens were waiting
    await b.acquire()
    assert clock.now == pytest.approx(101)  # third had to wait: capacity capped the refill


async def test_concurrent_callers_never_exceed_rate() -> None:
    clock = FakeClock()
    b = bucket(clock, capacity=1, rate=0.5)
    times: list[float] = []

    async def call() -> None:
        await b.acquire()
        times.append(clock.now)

    await asyncio.gather(*(call() for _ in range(20)))
    times.sort()
    # any 10 s window holds at most capacity + rate * 10 = 6 calls
    assert max(sum(1 for t in times if start <= t <= start + 10) for start in times) <= 6


def test_rejects_bad_config() -> None:
    with pytest.raises(ValueError):
        TokenBucket(0, 1.0)
    with pytest.raises(ValueError):
        TokenBucket(1, 0)


def window(clock: FakeClock) -> SlidingWindow:
    return SlidingWindow(6, 11.0, clock=clock, sleep=clock.sleep)


async def test_sliding_window_lets_six_go_at_once_then_seventh_waits_11_s() -> None:
    clock = FakeClock()
    w = window(clock)
    times = []
    for _ in range(7):
        await w.acquire()
        times.append(clock.now)
    assert times == pytest.approx([0] * 6 + [11])


async def test_sliding_window_never_allows_more_than_six_in_10_s() -> None:
    clock = FakeClock()
    w = window(clock)
    times = []
    for gap in [0, 0, 0, 3, 0, 1, 0, 0, 7, 0, 0, 0, 0, 0, 2, 9, 0, 0, 0, 0]:
        clock.now += gap  # idle time between calls
        await w.acquire()
        times.append(clock.now)
    assert max(sum(1 for t in times if start <= t < start + 10) for start in times) <= 6


async def test_sliding_window_holds_for_concurrent_callers() -> None:
    # A fake clock can't model concurrent sleepers, so this one runs on real time, scaled down:
    # 6 calls per 0.11 s, checked against 0.10 s windows.
    w = SlidingWindow(6, 0.11)
    times: list[float] = []

    async def call() -> None:
        await w.acquire()
        times.append(time.monotonic())

    await asyncio.gather(*(call() for _ in range(20)))
    times.sort()
    assert max(sum(1 for t in times if start <= t < start + 0.10) for start in times) <= 6


def test_sliding_window_rejects_bad_config() -> None:
    with pytest.raises(ValueError):
        SlidingWindow(0, 11.0)
    with pytest.raises(ValueError):
        SlidingWindow(6, 0)


async def test_sliding_window_ends_on_fractional_times() -> None:
    clock = FakeClock()
    clock.now = 0.1
    w = window(clock)
    for _ in range(7):
        await asyncio.wait_for(w.acquire(), 1)  # never spins on float rounding
    assert clock.now == pytest.approx(11.1)
