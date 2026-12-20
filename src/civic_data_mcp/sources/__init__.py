"""Source adapters: one module per upstream API.

An adapter only fetches raw payloads; `normalise` maps them to the common model.
Adding a country means adding a module here, nothing else changes.
"""

from typing import Any, Protocol

import httpx


class Source(Protocol):
    id: str  # stable id used in tool output, e.g. "data.gov.sg"
    country: str  # ISO 3166-1 alpha-2

    async def fetch(self, http: httpx.AsyncClient, dataset: str) -> Any:
        """Return the raw JSON payload for one dataset of this source."""
        ...
