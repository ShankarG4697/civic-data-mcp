"""In-memory TTL cache that remembers when each value was fetched."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class Cached[T]:
    value: T
    fetched_at: datetime  # wall-clock, shown to users as data freshness


class TTLCache[T]:
    # ponytail: per-process dict, no eviction beyond TTL; swap for an LRU or Redis if memory or
    # multi-process sharing ever matters.
    def __init__(self, ttl_seconds: float) -> None:
        self._ttl = ttl_seconds
        self._entries: dict[str, tuple[float, Cached[T]]] = {}

    def get(self, key: str) -> Cached[T] | None:
        entry = self._entries.get(key)
        if entry is None or time.monotonic() - entry[0] > self._ttl:
            return None
        return entry[1]

    def set(self, key: str, value: T) -> Cached[T]:
        cached = Cached(value, datetime.now(UTC))
        self._entries[key] = (time.monotonic(), cached)
        return cached
