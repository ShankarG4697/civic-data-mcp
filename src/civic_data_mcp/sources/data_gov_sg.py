"""Singapore, data.gov.sg real-time APIs. No API key needed.

Docs: https://guide.data.gov.sg/developer-guide/real-time-apis
The guide documents only PM2.5; the weather endpoint shapes below were taken from live calls.
All endpoints used here answered without an API key (checked 2026-12-20).
"""

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from civic_data_mcp.models import Location, Reading
from civic_data_mcp.ratelimit import TokenBucket
from civic_data_mcp.sources import UpstreamError, get_with_retry, parse

BASE_URL = "https://api-open.data.gov.sg/v2/real-time/api"
LICENCE = "Singapore Open Data Licence v1.0"
LICENCE_URL = "https://data.gov.sg/open-data-licence"

# measure name -> endpoint path
WEATHER = {
    "air_temperature": "air-temperature",
    "rainfall_5min": "rainfall",  # 5-minute total
    "relative_humidity": "relative-humidity",
    "wind_speed": "wind-speed",  # 10-minute average, the usual convention
    "wind_direction": "wind-direction",
}
PM25 = "pm25"
PM25_UNIT = "µg/m³"  # not in the response; stated in the guide

# How often upstream publishes a new value; the cache TTL. Weather updates every minute
# (rainfall totals every 5), PM2.5 hourly.
UPDATE_INTERVALS = {
    "air_temperature": timedelta(minutes=1),
    "rainfall_5min": timedelta(minutes=5),
    "relative_humidity": timedelta(minutes=1),
    "wind_speed": timedelta(minutes=1),
    "wind_direction": timedelta(minutes=1),
    PM25: timedelta(hours=1),
}

# upstream unit -> unit used in `Reading`
UNITS = {"deg C": "°C", "mm": "mm", "percentage": "%", "knots": "kn", "degrees": "°"}


# Wire format. Only the fields we use; extra fields are ignored.
class _Location(BaseModel):
    latitude: float
    longitude: float


class _Station(BaseModel):
    id: str
    name: str
    location: _Location


class _Value(BaseModel):
    station_id: str = Field(alias="stationId")
    value: float | None  # null when a station has no reading; skipped


class _Snapshot(BaseModel):
    timestamp: AwareDatetime
    data: list[_Value]


class _WeatherData(BaseModel):
    stations: list[_Station]
    readings: list[_Snapshot]
    reading_unit: str = Field(alias="readingUnit")


class _Region(BaseModel):
    name: str
    label_location: _Location = Field(alias="labelLocation")


class _PM25Readings(BaseModel):
    # region -> value. The guide also lists "national"; live responses have only the 5 regions.
    pm25_one_hourly: dict[str, float | None]


class _PM25Item(BaseModel):
    timestamp: AwareDatetime
    readings: _PM25Readings


class _PM25Data(BaseModel):
    region_metadata: list[_Region] = Field(alias="regionMetadata")
    items: list[_PM25Item]


class _Envelope(BaseModel):
    # Checked before `data` is validated, so an error response never fails on its data shape.
    code: int
    error_msg: str | None = Field(default=None, alias="errorMsg")
    data: Any = None


class DataGovSg:
    id = "data.gov.sg"
    country = "SG"
    measures = frozenset(WEATHER) | {PM25}
    update_intervals: Mapping[str, timedelta] = UPDATE_INTERVALS
    notice: str | None = None

    def __init__(
        self, http: httpx.AsyncClient, bucket: TokenBucket | None = None, retries: int = 3
    ) -> None:
        self._http = http
        self._retries = retries
        # Upstream allows 6 keyless calls per fixed 10 s window. A bucket allows
        # capacity + rate * 10 calls in any 10 s: 1 + 0.4 * 10 = 5, one call of margin for
        # network latency. The bucket is per instance, so share one instance per process.
        self._bucket = bucket or TokenBucket(capacity=1, refill_per_second=0.4)

    async def fetch(self, measure: str) -> list[Reading]:
        if measure == PM25:
            return _pm25_readings(parse(_PM25Data, await self._get(PM25), "data.gov.sg pm25"))
        path = WEATHER.get(measure)
        if path is None:
            raise ValueError(
                f"unknown measure {measure!r}, expected one of {sorted(self.measures)}"
            )
        data = parse(_WeatherData, await self._get(path), f"data.gov.sg {path}")
        return _weather_readings(data, measure)

    async def _get(self, path: str) -> Any:
        """Return the envelope's `data`, or raise UpstreamError for any HTTP or API error."""
        response = await get_with_retry(
            self._http, f"{BASE_URL}/{path}", self._bucket, retries=self._retries
        )
        try:
            body: _Envelope | None = _Envelope.model_validate_json(response.content)
        except ValidationError:
            body = None
        if response.is_error or body is None or body.code != 0 or body.data is None:
            detail = f"code {body.code}: {body.error_msg}" if body else "unexpected response body"
            raise UpstreamError(f"data.gov.sg {path}: HTTP {response.status_code}, {detail}")
        return body.data


def _location(loc: _Location | None) -> Location | None:
    return Location(latitude=loc.latitude, longitude=loc.longitude) if loc else None


def _weather_readings(data: _WeatherData, measure: str) -> list[Reading]:
    if not data.readings:
        return []
    snap = max(data.readings, key=lambda s: s.timestamp)  # latest only
    stations = {s.id: s for s in data.stations}
    unit = UNITS.get(data.reading_unit, data.reading_unit)
    readings = []
    for v in snap.data:
        station = stations.get(v.station_id)
        if v.value is not None:
            name = station.name if station else None
            loc = _location(station.location if station else None)
            readings.append(
                _reading(measure, unit, v.station_id, name, loc, v.value, snap.timestamp)
            )
    return readings


def _pm25_readings(data: _PM25Data) -> list[Reading]:
    if not data.items:
        return []
    item = max(data.items, key=lambda i: i.timestamp)  # latest only
    regions = {r.name: r.label_location for r in data.region_metadata}
    return [
        _reading(
            PM25, PM25_UNIT, region, region, _location(regions.get(region)), value, item.timestamp
        )
        for region, value in item.readings.pm25_one_hourly.items()
        if value is not None
    ]


def _reading(
    measure: str,
    unit: str,
    station_id: str,
    station_name: str | None,
    location: Location | None,
    value: float,
    observed_at: datetime,
) -> Reading:
    return Reading(
        source=DataGovSg.id,
        licence=LICENCE,
        licence_url=LICENCE_URL,
        station_id=station_id,
        station_name=station_name,
        location=location,
        measure=measure,
        unit=unit,
        value=value,
        observed_at=observed_at,
    )
