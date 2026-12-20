"""Source adapters: one module per upstream API.

Each adapter fetches its API's raw payload, validates it and normalises it to
`models.Reading`. Adding a country means adding a module here; nothing else changes.
"""

from typing import Protocol

import httpx

from civic_data_mcp.models import Reading

USER_AGENT = "civic-data-mcp (+https://github.com/ShankarG4697/civic-data-mcp)"


class UpstreamError(Exception):
    """The upstream API answered, but with an error instead of data."""


class Source(Protocol):
    id: str  # stable id used in tool output, e.g. "data.gov.sg"
    country: str  # ISO 3166-1 alpha-2
    measures: frozenset[str]  # measure names `fetch` accepts

    async def fetch(self, measure: str) -> list[Reading]:
        """Return the latest readings for one measure."""
        ...


def make_client() -> httpx.AsyncClient:
    """Shared HTTP client: bounded timeouts, no redirects, identifying User-Agent."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0),
        headers={"User-Agent": USER_AGENT},
    )
