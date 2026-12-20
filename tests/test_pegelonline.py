from datetime import UTC
from typing import Any

import httpx
import pytest

from civic_data_mcp.models import Reading
from civic_data_mcp.sources import Source, UpstreamError, make_client
from civic_data_mcp.sources.pegelonline import Pegelonline


async def fetch_offline(
    payload: Any, status: int = 200, measure: str = "water_level"
) -> list[Reading]:
    transport = httpx.MockTransport(lambda req: httpx.Response(status, json=payload))
    async with httpx.AsyncClient(transport=transport) as http:
        return await Pegelonline(http, retries=0).fetch(measure)


def station(**overrides: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "uuid": "u1",
        "longname": "KOBLENZ",
        "water": {"shortname": "MOSEL", "longname": "MOSEL"},
        "latitude": 50.36,
        "longitude": 7.6,
        "timeseries": [
            {
                "shortname": "W",
                "unit": "cm",
                "currentMeasurement": {
                    "timestamp": "2026-12-20T09:15:00+01:00",
                    "value": 89.0,
                    "stateMnwMhw": "normal",
                },
            }
        ],
    }
    return s | overrides


def with_timeseries(**changes: Any) -> dict[str, Any]:
    s = station()
    ts = s["timeseries"][0]
    for key, value in changes.items():
        if key in ("value", "stateMnwMhw"):
            ts["currentMeasurement"][key] = value
        else:
            ts[key] = value
    return s


async def test_satisfies_source_protocol() -> None:
    async with make_client() as http:
        source: Source = Pegelonline(http)  # checked by mypy
        assert source.measures == {"water_level"} == source.update_intervals.keys()
        assert source.notice and "raw data" in source.notice


@pytest.mark.vcr
async def test_water_level_recorded() -> None:
    async with make_client() as http:
        readings = await Pegelonline(http, waters=["MOSEL"]).fetch("water_level")

    assert len(readings) > 10
    for r in readings:
        assert r.source == "pegelonline" and r.measure == "water_level"
        assert r.licence == "Datenlizenz Deutschland Zero 2.0"
        assert r.observed_at.tzinfo == UTC
        assert r.station_name and r.station_name.endswith("(MOSEL)")
    assert {r.unit for r in readings} == {"cm"}
    [koblenz] = [r for r in readings if r.note]  # KOBLENZ (UP), under maintenance
    assert koblenz.note == "Wartungsarbeiten. Wasserstände unplausibel"  # upstream's caveat


async def test_maps_station_and_converts_time_to_utc() -> None:
    [r] = await fetch_offline([station()])
    assert (r.station_id, r.station_name, r.value, r.unit) == ("u1", "KOBLENZ (MOSEL)", 89, "cm")
    assert r.observed_at.hour == 8 and r.location is not None and r.note is None


async def test_station_without_coordinates_or_measurement() -> None:
    no_coords = station(uuid="a", latitude=None, longitude=None)
    no_value = station(uuid="b", timeseries=[{"shortname": "W", "unit": "cm"}])
    readings = await fetch_offline([no_coords, no_value])
    assert [(r.station_id, r.location) for r in readings] == [("a", None)]


async def test_out_dated_measurement_is_skipped() -> None:
    assert await fetch_offline([with_timeseries(stateMnwMhw="out-dated")]) == []


async def test_commented_measurement_keeps_upstream_note() -> None:
    s = with_timeseries(stateMnwMhw="commented", comment={"shortDescription": "Messwerte falsch"})
    [r] = await fetch_offline([s])
    assert r.note == "Messwerte falsch"


@pytest.mark.parametrize(
    ("unit", "value", "expected"),
    [
        pytest.param("cm", 250, [250.0], id="cm-above-gauge-zero"),
        pytest.param("m+PNP", 2.5, [250.0], id="metres-above-gauge-zero"),
        pytest.param("m+NN", 72.3, [], id="sea-level-skipped"),
        pytest.param("ft", 3, [], id="unknown-unit-skipped"),
    ],
)
async def test_units(unit: str, value: float, expected: list[float]) -> None:
    readings = await fetch_offline([with_timeseries(unit=unit, value=value)])
    assert [r.value for r in readings] == expected
    assert all(r.unit == "cm" for r in readings)


async def test_malformed_station_is_skipped_not_fatal() -> None:
    readings = await fetch_offline([station(water=None), station(uuid="ok")])
    assert [r.station_id for r in readings] == ["ok"]


@pytest.mark.parametrize(
    ("status", "payload", "match"),
    [
        pytest.param(
            404,
            {"status": 404, "message": "Station does not exist."},
            "Station does not exist",
            id="api-error",
        ),
        pytest.param(301, None, "HTTP 301", id="redirect"),
        pytest.param(200, {"not": "a list"}, "unexpected response body", id="wrong-type"),
        pytest.param(200, [{"uuid": 1}], "no valid stations", id="all-invalid"),
    ],
)
async def test_bad_responses_raise_upstream_error(status: int, payload: Any, match: str) -> None:
    with pytest.raises(UpstreamError, match=match):
        await fetch_offline(payload, status)


async def test_waters_filter_accepts_a_single_name_and_scopes_the_id() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["waters"])
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        rhine = Pegelonline(http, retries=0, waters="RHEIN")
        await rhine.fetch("water_level")
        assert seen == ["RHEIN"]
        assert rhine.id == "pegelonline:RHEIN" != Pegelonline(http).id


async def test_unknown_measure_raises() -> None:
    with pytest.raises(ValueError, match="unknown measure"):
        await fetch_offline([], measure="discharge")
