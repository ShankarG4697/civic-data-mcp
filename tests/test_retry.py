import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from civic_data_mcp.ratelimit import Limiter, SlidingWindow, TokenBucket
from civic_data_mcp.sources import UpstreamError, get_with_retry, retry_after_seconds

URL = "https://example.org/data"


class Recorder:
    """Fake upstream: serves queued responses (or raises queued errors) and logs fake sleeps."""

    def __init__(self, *outcomes: httpx.Response | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    async def get(self, bucket: Limiter | None = None, **kwargs: Any) -> httpx.Response:
        bucket = bucket or TokenBucket(100, 100)
        kwargs = {"sleep": self.sleep, "jitter": lambda: 1.0} | kwargs
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.handler)) as http:
            return await get_with_retry(http, URL, bucket, **kwargs)


async def test_success_needs_no_retry() -> None:
    r = Recorder(httpx.Response(200))
    assert (await r.get()).status_code == 200
    assert (r.calls, r.sleeps) == (1, [])


async def test_retries_429_and_5xx_with_exponential_backoff() -> None:
    r = Recorder(httpx.Response(429), httpx.Response(503), httpx.Response(500), httpx.Response(200))
    assert (await r.get()).status_code == 200
    assert r.sleeps == [2, 4, 8]


async def test_gives_up_after_retries_and_returns_last_response() -> None:
    r = Recorder(*(httpx.Response(502) for _ in range(4)))
    assert (await r.get()).status_code == 502
    assert r.calls == 4


async def test_honours_retry_after_seconds() -> None:
    r = Recorder(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200))
    await r.get()
    assert r.sleeps == [7]


async def test_retry_after_longer_than_max_delay_returns_immediately() -> None:
    r = Recorder(httpx.Response(429, headers={"Retry-After": "3600"}))
    assert (await r.get()).status_code == 429
    assert (r.calls, r.sleeps) == (1, [])


async def test_backoff_is_capped_at_max_delay() -> None:
    r = Recorder(httpx.Response(500), httpx.Response(500), httpx.Response(200))
    await r.get(backoff=20, max_delay=30)
    assert r.sleeps == [20, 30]


async def test_does_not_retry_other_client_errors() -> None:
    r = Recorder(httpx.Response(404))
    assert (await r.get()).status_code == 404
    assert r.calls == 1


async def test_retries_timeouts_then_raises_upstream_error() -> None:
    r = Recorder(*(httpx.ReadTimeout("slow") for _ in range(4)))
    with pytest.raises(UpstreamError, match="ReadTimeout"):
        await r.get()
    assert r.calls == 4


async def test_every_attempt_takes_a_rate_limit_token() -> None:
    taken = 0

    class CountingBucket(TokenBucket):
        async def acquire(self) -> None:
            nonlocal taken
            taken += 1

    r = Recorder(httpx.Response(503), httpx.Response(200))
    await r.get(CountingBucket(1, 1))
    assert taken == 2


async def test_retries_use_up_sliding_window_slots() -> None:
    now = 0.0

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    window = SlidingWindow(6, 11.0, clock=lambda: now, sleep=sleep)
    r = Recorder(httpx.Response(503), httpx.Response(503), httpx.Response(200))
    await r.get(window, sleep=sleep)  # 3 attempts, 2 + 4 s of backoff
    assert now == 6
    for _ in range(3):
        await window.acquire()
    assert now == 6  # 3 + 3 slots used
    await window.acquire()
    assert now == 11  # the 7th waits until the first attempt is 11 s old


async def test_jitter_scales_backoff() -> None:
    r = Recorder(httpx.Response(500), httpx.Response(200))
    await r.get(jitter=lambda: 0.5)
    assert r.sleeps == [1]


async def test_non_retryable_transport_error_fails_at_once() -> None:
    r = Recorder(httpx.UnsupportedProtocol("ftp"))
    with pytest.raises(UpstreamError, match="UnsupportedProtocol"):
        await r.get()
    assert (r.calls, r.sleeps) == (1, [])


async def test_deadline_bounds_the_whole_call() -> None:
    r = Recorder(*(httpx.Response(503) for _ in range(4)))
    with pytest.raises(UpstreamError, match=r"no answer within 0\.05 s"):
        await r.get(sleep=asyncio.sleep, backoff=0.04, deadline=0.05)


async def test_negative_retries_rejected() -> None:
    with pytest.raises(ValueError, match="retries"):
        await Recorder().get(retries=-1)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        pytest.param(None, None, id="absent"),
        pytest.param("12", 12.0, id="seconds"),
        pytest.param("Sun, 20 Dec 2026 08:00:30 GMT", 30.0, id="http-date"),
        pytest.param("Sun, 20 Dec 2026 07:59:00 GMT", 0.0, id="date-in-past"),
        pytest.param("soon", None, id="invalid"),
        pytest.param("\u00b2", None, id="superscript-digit"),
    ],
)
def test_retry_after_parsing(header: str | None, expected: float | None) -> None:
    now = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    assert retry_after_seconds(header, now) == expected
