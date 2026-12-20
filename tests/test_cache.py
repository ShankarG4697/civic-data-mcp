import time

from civic_data_mcp.cache import TTLCache


def test_ttl_cache_returns_fresh_value_with_fetch_time_then_expires() -> None:
    cache: TTLCache[int] = TTLCache(ttl_seconds=0.05)
    stored = cache.set("k", 1)

    hit = cache.get("k")
    assert hit == stored and hit.value == 1 and hit.fetched_at.tzinfo is not None

    time.sleep(0.06)
    assert cache.get("k") is None
