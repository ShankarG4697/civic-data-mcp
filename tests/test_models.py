from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from civic_data_mcp.models import Reading


def reading(observed_at: str) -> Reading:
    return Reading.model_validate(
        {
            "source": "test",
            "licence": "Test Licence",
            "licence_url": "https://example.org/licence",
            "station_id": "S1",
            "measure": "air_temperature",
            "unit": "°C",
            "value": 25.5,
            "observed_at": observed_at,
        }
    )


def test_observed_at_is_converted_to_utc() -> None:
    r = reading("2026-12-20T15:53:00+08:00")
    assert r.observed_at == datetime(2026, 12, 20, 7, 53, tzinfo=UTC)
    assert r.observed_at.utcoffset() == timedelta(0)


def test_naive_time_is_rejected() -> None:
    with pytest.raises(ValidationError):
        reading("2026-12-20T15:53:00")


def test_age_and_stale() -> None:
    r = reading("2026-12-20T07:00:00Z")
    now = datetime(2026, 12, 20, 7, 10, tzinfo=UTC)
    assert r.age(now) == timedelta(minutes=10)
    assert r.is_stale(timedelta(minutes=5), now)
    assert not r.is_stale(timedelta(minutes=15), now)


def test_age_rejects_naive_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        reading("2026-12-20T07:00:00Z").age(datetime(2026, 12, 20, 7, 10))
