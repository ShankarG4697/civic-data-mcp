import json
from datetime import UTC
from typing import Any

import httpx
import pytest

from civic_data_mcp.sources import Source, UpstreamError, make_client
from civic_data_mcp.sources.data_gov_sg import DataGovSg


def offline(handler: Any) -> DataGovSg:
    # retries=0: error tests check one response; retry behaviour is tested in test_retry.py
    return DataGovSg(httpx.AsyncClient(transport=httpx.MockTransport(handler)), retries=0)


def test_satisfies_source_protocol() -> None:
    source: Source = DataGovSg(make_client())  # checked by mypy
    assert {"air_temperature", "rainfall_5min"} <= source.measures
    assert source.update_intervals.keys() == source.measures


@pytest.mark.vcr
async def test_air_temperature_recorded() -> None:
    async with make_client() as http:
        readings = await DataGovSg(http).fetch("air_temperature")

    assert len(readings) > 10
    for r in readings:
        assert r.source == "data.gov.sg" and r.measure == "air_temperature" and r.unit == "°C"
        assert r.licence == "Singapore Open Data Licence v1.0"
        assert r.observed_at.tzinfo == UTC
        assert r.station_name and r.location
        assert 15 <= r.value <= 40


@pytest.mark.vcr
async def test_rainfall_recorded() -> None:
    async with make_client() as http:
        readings = await DataGovSg(http).fetch("rainfall_5min")

    assert len(readings) > 50
    assert all(r.unit == "mm" and r.value >= 0 for r in readings)


async def test_reading_for_unlisted_station_has_no_name_or_location() -> None:
    payload = {
        "code": 0,
        "data": {
            "stations": [],
            "readings": [
                {"timestamp": "2026-12-20T15:53:00+08:00", "data": [{"stationId": "X", "value": 1}]}
            ],
            "readingUnit": "deg C",
        },
    }
    [r] = await offline(lambda req: httpx.Response(200, json=payload)).fetch("air_temperature")
    assert (r.station_id, r.station_name, r.location) == ("X", None, None)


@pytest.mark.parametrize(
    ("status", "body", "match"),
    [
        pytest.param(200, {"code": 4, "data": None, "errorMsg": "nope"}, "code 4: nope", id="null"),
        pytest.param(
            200, {"code": 17, "data": {}, "errorMsg": "Not found"}, "Not found", id="empty"
        ),
        pytest.param(200, {"code": 4, "data": None, "errorMsg": None}, "code 4", id="no-message"),
        pytest.param(
            429,
            {"code": 24, "name": "TOO_MANY_REQUESTS", "data": None, "errorMsg": "Rate limit"},
            "HTTP 429, code 24: Rate limit",
            id="rate-limited",
        ),
        pytest.param(502, "<html>Bad gateway</html>", "HTTP 502, unexpected", id="not-json"),
    ],
)
async def test_upstream_errors_raise_upstream_error(status: int, body: Any, match: str) -> None:
    text = body if isinstance(body, str) else json.dumps(body)
    with pytest.raises(UpstreamError, match=match):
        await offline(lambda req: httpx.Response(status, text=text)).fetch("rainfall_5min")


async def test_keeps_latest_snapshot_and_skips_null_values() -> None:
    def snap(ts: str, values: dict[str, float | None]) -> dict[str, Any]:
        return {"timestamp": ts, "data": [{"stationId": k, "value": v} for k, v in values.items()]}

    payload = {
        "code": 0,
        "data": {
            "stations": [],
            "readings": [
                snap("2026-12-20T16:00:00+08:00", {"A": 2, "B": None}),
                snap("2026-12-20T15:55:00+08:00", {"A": 1, "B": 1}),
            ],
            "readingUnit": "mm",
        },
    }
    readings = await offline(lambda req: httpx.Response(200, json=payload)).fetch("rainfall_5min")
    assert [(r.station_id, r.value, r.observed_at.minute) for r in readings] == [("A", 2, 0)]


async def test_unexpected_data_shape_raises_upstream_error() -> None:
    payload = {"code": 0, "data": {"stations": "nope"}}
    with pytest.raises(UpstreamError, match="unexpected response shape"):
        await offline(lambda req: httpx.Response(200, json=payload)).fetch("air_temperature")


async def test_unknown_measure_raises() -> None:
    with pytest.raises(ValueError, match="unknown measure"):
        await offline(lambda req: httpx.Response(500)).fetch("snowfall")


@pytest.mark.vcr
@pytest.mark.parametrize(
    ("measure", "unit", "low", "high"),
    [
        pytest.param("relative_humidity", "%", 0, 100, id="relative_humidity"),
        pytest.param("wind_speed", "kn", 0, 100, id="wind_speed"),
        pytest.param("wind_direction", "°", 0, 360, id="wind_direction"),
    ],
)
async def test_more_weather_measures_recorded(
    measure: str, unit: str, low: float, high: float
) -> None:
    async with make_client() as http:
        readings = await DataGovSg(http).fetch(measure)

    assert len(readings) > 10
    for r in readings:
        assert r.measure == measure and r.unit == unit and r.station_name and r.location
        assert low <= r.value <= high


@pytest.mark.vcr
async def test_pm25_recorded() -> None:
    async with make_client() as http:
        readings = await DataGovSg(http).fetch("pm25")

    by_region = {r.station_id: r for r in readings}
    assert {"north", "south", "east", "west", "central"} <= by_region.keys()
    for r in readings:
        assert r.unit == "µg/m³" and r.value >= 0 and r.observed_at.tzinfo == UTC
    assert by_region["north"].location is not None


async def test_pm25_region_without_metadata_has_no_location() -> None:
    payload = {
        "code": 0,
        "data": {
            "regionMetadata": [],
            "items": [
                {
                    "timestamp": "2026-12-20T15:00:00+08:00",
                    "readings": {"pm25_one_hourly": {"national": 5}},
                }
            ],
        },
    }
    [r] = await offline(lambda req: httpx.Response(200, json=payload)).fetch("pm25")
    assert (r.station_id, r.location, r.value) == ("national", None, 5)
