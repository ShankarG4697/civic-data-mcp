"""Source adapters: one module per upstream API.

Each adapter fetches its API's raw payload, validates it and normalises it to
`models.Reading`. Adding a country means adding a module here; nothing else changes.
"""

import asyncio
import email.utils
import random
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from civic_data_mcp.models import Dataset, Reading
from civic_data_mcp.ratelimit import TokenBucket

USER_AGENT = "civic-data-mcp (+https://github.com/ShankarG4697/civic-data-mcp)"


class UpstreamError(Exception):
    """The upstream API could not be reached, or answered with an error instead of data."""


class Source(Protocol):
    id: str  # stable id used in tool output, e.g. "data.gov.sg"
    country: str  # ISO 3166-1 alpha-2
    measures: frozenset[str]  # measure names `fetch` accepts
    update_intervals: Mapping[str, timedelta]  # how often upstream refreshes each measure
    licence: str  # one licence covers all of a source's readings
    licence_url: str
    notice: str | None  # caveat to show users with this source's data, e.g. "unchecked raw data"

    async def fetch(self, measure: str) -> list[Reading]:
        """Return the latest readings for one measure."""
        ...


def parse[M: BaseModel](model: type[M], data: Any, what: str) -> M:
    """Validate an upstream payload. A shape we don't understand is an UpstreamError, so callers
    (and the cache's stale fallback) handle it like any other upstream failure."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise UpstreamError(
            f"{what}: unexpected response shape ({exc.error_count()} errors)"
        ) from exc


class Catalogue(Protocol):
    id: str  # catalogue id used in tool output, e.g. "govdata"

    async def describe(self, dataset_id: str) -> Dataset:
        """Return one dataset's metadata, including its licences."""
        ...


def make_client() -> httpx.AsyncClient:
    """Shared HTTP client: bounded timeouts, no redirects, identifying User-Agent."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0),
        headers={"User-Agent": USER_AGENT},
    )


RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# Failures worth retrying; other httpx errors (bad URL, proxy, protocol misuse) fail at once.
RETRYABLE_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


def _jitter() -> float:
    return random.uniform(0.5, 1.0)  # spreads out callers that failed together


async def get_with_retry(
    http: httpx.AsyncClient,
    url: str,
    bucket: TokenBucket,
    *,
    params: Mapping[str, str] | None = None,
    retries: int = 3,
    backoff: float = 2.0,
    max_delay: float = 30.0,
    deadline: float = 45.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter: Callable[[], float] = _jitter,
) -> httpx.Response:
    """GET `url`, retrying 429, 5xx and network errors; every attempt takes a rate-limit token.

    Waits `Retry-After` when the server sends it, else `backoff * 2**attempt` seconds scaled by
    a random 0.5-1.0 (1-2, 2-4, 4-8 s by default). Gives up early when `Retry-After` exceeds
    `max_delay`. The whole call, waits included, ends after `deadline` seconds. Returns the last
    response, so the caller turns an error status into its own error; network failures raise
    `UpstreamError`.
    """
    if retries < 0:
        raise ValueError("retries must be >= 0")
    try:
        async with asyncio.timeout(deadline):
            for attempt in range(retries + 1):
                await bucket.acquire()
                wait = backoff * 2 ** min(attempt, 30)
                try:
                    response = await http.get(url, params=params)
                except RETRYABLE_ERRORS as exc:
                    if attempt == retries:
                        raise UpstreamError(f"{url}: {type(exc).__name__}: {exc}") from exc
                    delay = wait * jitter()
                except httpx.HTTPError as exc:
                    raise UpstreamError(f"{url}: {type(exc).__name__}: {exc}") from exc
                else:
                    if response.status_code not in RETRYABLE_STATUS or attempt == retries:
                        return response
                    asked = retry_after_seconds(response.headers.get("Retry-After"))
                    if asked is not None and asked > max_delay:
                        return response
                    delay = wait * jitter() if asked is None else asked
                await sleep(min(delay, max_delay))
    except TimeoutError as exc:
        raise UpstreamError(f"{url}: no answer within {deadline:g} s") from exc
    raise AssertionError("unreachable")


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """Parse a Retry-After header: delay in seconds, or an HTTP date. None if absent or invalid."""
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())
