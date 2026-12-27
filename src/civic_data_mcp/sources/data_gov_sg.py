"""Singapore, data.gov.sg real-time APIs. No API key needed.

Docs: https://guide.data.gov.sg/developer-guide/real-time-apis
The guide documents only PM2.5; the weather endpoint shapes below were taken from live calls.
All endpoints used here answered without an API key (checked 2026-12-20).
"""

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import AliasChoices, AwareDatetime, BaseModel, Field, ValidationError

from civic_data_mcp.models import Dataset, DatasetSummary, Licence, Location, Reading
from civic_data_mcp.ratelimit import Limiter, SlidingWindow, TokenBucket
from civic_data_mcp.sources import UpstreamError, get_with_retry, parse

BASE_URL = "https://api-open.data.gov.sg/v2/real-time/api"
LICENCE = "Singapore Open Data Licence v1.0"
LICENCE_URL = "https://data.gov.sg/open-data-licence"
# The guide: "All data is available under the Singapore Open Data Licence"; no per-dataset field.
LICENCES = [Licence(name=LICENCE, url=LICENCE_URL)]
CATALOGUE_URL = "https://api-production.data.gov.sg/v2/public/api"
DATASET_ID = re.compile(r"d_[0-9a-f]{32}")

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
    licence = LICENCE
    licence_url = LICENCE_URL
    notice: str | None = None

    def __init__(
        self, http: httpx.AsyncClient, bucket: Limiter | None = None, retries: int = 3
    ) -> None:
        self._http = http
        self._retries = retries
        # Upstream allows 6 keyless calls per 10 s. At most 6 calls start in any sliding 11 s,
        # so 6 go at once and none waits needlessly; the extra second covers network delay
        # between our clock and upstream's. A token bucket can't do both: one sized for a burst
        # of 6 also refills, allowing up to 12 in 10 s. Retries take a slot too. The limit is
        # per instance, so share one instance per process.
        self._bucket = bucket or SlidingWindow(max_calls=6, window=11.0)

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
        return await _get_data(self._http, BASE_URL, path, self._bucket, self._retries)


async def _get_data(
    http: httpx.AsyncClient,
    base_url: str,
    path: str,
    bucket: Limiter,
    retries: int,
    params: Mapping[str, str] | None = None,
) -> Any:
    """Return the envelope's `data`, or raise UpstreamError for any HTTP or API error."""
    response = await get_with_retry(
        http, f"{base_url}/{path}", bucket, params=params, retries=retries
    )
    try:
        body: _Envelope | None = _Envelope.model_validate_json(response.content)
    except ValidationError:
        body = None
    if response.is_error or body is None or body.code != 0 or body.data is None:
        detail = f"code {body.code}: {body.error_msg}" if body else "unexpected response body"
        raise UpstreamError(f"data.gov.sg {path}: HTTP {response.status_code}, {detail}")
    return body.data


# Catalogue. The API lists datasets page by page and describes one dataset; it has no keyword
# search (the website's search is not in the public API).
class _CatalogueEntry(BaseModel):
    dataset_id: str = Field(alias="datasetId")
    name: str
    description: str | None = None
    format: str | None = None
    last_updated_at: AwareDatetime | None = Field(default=None, alias="lastUpdatedAt")
    managed_by: str | None = Field(
        default=None, validation_alias=AliasChoices("managedBy", "managedByAgencyName")
    )
    is_deprecated: bool = Field(default=False, alias="isDeprecated")


class _CataloguePage(BaseModel):
    datasets: list[Any]  # entries validated one by one, see browse()


class DataGovSgCatalogue:
    id = "data.gov.sg"

    def __init__(
        self, http: httpx.AsyncClient, bucket: TokenBucket | None = None, retries: int = 3
    ) -> None:
        self._http = http
        self._retries = retries
        # No published limit for catalogue calls (the guide lists limits per API: realtime,
        # datastore, downloads). Kept at the old, gentler pace: 1 call per 2.5 s, in a bucket of
        # its own.
        self._bucket = bucket or TokenBucket(capacity=1, refill_per_second=0.4)

    async def browse(self, page: int = 1) -> list[DatasetSummary]:
        """One page (10 datasets) of the catalogue, in the API's order."""
        if page < 1:
            raise ValueError("page must be >= 1")
        data = await _get_data(
            self._http, CATALOGUE_URL, "datasets", self._bucket, self._retries, {"page": str(page)}
        )
        items = parse(_CataloguePage, data, "data.gov.sg datasets").datasets
        summaries = []
        for item in items:
            try:
                entry = _CatalogueEntry.model_validate(item)
            except ValidationError:
                continue  # one malformed entry must not lose the page
            summaries.append(DatasetSummary(**_dataset_fields(entry)))
        if items and not summaries:
            raise UpstreamError(
                "data.gov.sg datasets: unexpected response shape (no valid entries)"
            )
        return summaries

    async def describe(self, dataset_id: str) -> Dataset:
        if not DATASET_ID.fullmatch(dataset_id):
            raise ValueError(f"not a data.gov.sg dataset id: {dataset_id!r}")
        data = await _get_data(
            self._http,
            CATALOGUE_URL,
            f"datasets/{dataset_id}/metadata",
            self._bucket,
            self._retries,
        )
        entry = parse(_CatalogueEntry, data, f"data.gov.sg dataset {dataset_id}")
        return Dataset(
            **_dataset_fields(entry),
            description=entry.description,
            formats=[entry.format] if entry.format else [],
        )


def _dataset_fields(entry: _CatalogueEntry) -> dict[str, Any]:
    return {
        "source": DataGovSgCatalogue.id,
        "id": entry.dataset_id,
        "title": entry.name,
        "publisher": entry.managed_by,
        "updated_at": entry.last_updated_at,
        "licences": LICENCES,
        "url": f"https://data.gov.sg/datasets/{entry.dataset_id}/view",
        "deprecated": entry.is_deprecated,
    }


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
