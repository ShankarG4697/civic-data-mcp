"""Germany, PEGELONLINE water levels from the federal waterways agency (WSV). No API key needed.

Docs: https://pegelonline.wsv.de/webservice/dokuRestapi
Licence: Datenlizenz Deutschland Zero 2.0. PEGELONLINE publishes unchecked raw data without
warranty ("ungeprüfte Rohdaten", User's Guide); that caveat is this source's `notice`.
"""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

import httpx
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from civic_data_mcp.models import Location, Reading
from civic_data_mcp.ratelimit import TokenBucket
from civic_data_mcp.sources import UpstreamError, get_with_retry

SOURCE_ID = "pegelonline"
BASE_URL = "https://pegelonline.wsv.de/webservices/rest-api/v2"
LICENCE = "Datenlizenz Deutschland Zero 2.0"
LICENCE_URL = "https://www.govdata.de/dl-de/zero-2-0"
NOTICE = "Unchecked raw data from PEGELONLINE (WSV), provided without warranty of accuracy."

# measure name -> PEGELONLINE timeseries shortname
TIMESERIES = {"water_level": "W"}
# Most gauges report every 15 minutes, some every minute.
UPDATE_INTERVALS = {"water_level": timedelta(minutes=15)}

# Water levels are relative to the gauge zero (Pegelnullpunkt, PNP), normally in cm; metres above
# PNP are converted to cm. About 1 in 10 gauges (mostly coastal) reports height above sea level
# ("m+NN") instead, a different reference frame: those are skipped so all values compare.
UNITS = {"cm": 1.0, "m+PNP": 100.0}

# Upstream marks values older than 25 hours "out-dated"; they are not current readings.
SKIPPED_STATES = {"out-dated"}


# Wire format. Only the fields we use; extra fields are ignored.
class _Measurement(BaseModel):
    timestamp: AwareDatetime
    value: float | None = None
    state: str | None = Field(default=None, alias="stateMnwMhw")


class _Comment(BaseModel):
    short_description: str = Field(alias="shortDescription")


class _Timeseries(BaseModel):
    shortname: str
    unit: str
    current: _Measurement | None = Field(default=None, alias="currentMeasurement")
    comment: _Comment | None = None  # e.g. "Wartungsarbeiten. Wasserstände unplausibel"


class _Water(BaseModel):
    longname: str


class _Station(BaseModel):
    uuid: str
    longname: str
    water: _Water
    latitude: float | None = None  # missing for some stations
    longitude: float | None = None
    timeseries: list[_Timeseries] = []


class _Error(BaseModel):
    message: str


class Pegelonline:
    country = "DE"
    measures = frozenset(TIMESERIES)
    update_intervals: Mapping[str, timedelta] = UPDATE_INTERVALS
    licence = LICENCE
    licence_url = LICENCE_URL
    notice: str | None = NOTICE

    def __init__(
        self,
        http: httpx.AsyncClient,
        bucket: TokenBucket | None = None,
        retries: int = 3,
        waters: Sequence[str] = (),
    ) -> None:
        """`waters` limits stations to the named rivers, e.g. ("RHEIN", "ELBE")."""
        if isinstance(waters, str):
            waters = (waters,)
        self._http = http
        self._retries = retries
        self._waters = ",".join(waters)
        # The id is the cache key, so a filtered instance must not share entries with others.
        self.id = f"{SOURCE_ID}:{self._waters}" if self._waters else SOURCE_ID
        # No published rate limit; one call returns every station, so stay gentle.
        self._bucket = bucket or TokenBucket(capacity=2, refill_per_second=0.5)

    async def fetch(self, measure: str) -> list[Reading]:
        timeseries = TIMESERIES.get(measure)
        if timeseries is None:
            raise ValueError(
                f"unknown measure {measure!r}, expected one of {sorted(self.measures)}"
            )
        params = {
            "includeTimeseries": "true",
            "includeCurrentMeasurement": "true",
            "timeseries": timeseries,
        }
        if self._waters:
            params["waters"] = self._waters
        response = await get_with_retry(
            self._http,
            f"{BASE_URL}/stations.json",
            self._bucket,
            params=params,
            retries=self._retries,
        )
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        if not response.is_success:
            detail = body.get("message") if isinstance(body, dict) else None
            raise UpstreamError(
                f"pegelonline: HTTP {response.status_code}, {detail or 'unexpected response body'}"
            )
        if not isinstance(body, list):
            raise UpstreamError("pegelonline: unexpected response body")
        stations = _valid_stations(body)
        return _readings(stations, measure, timeseries)


def _valid_stations(items: list[Any]) -> list[_Station]:
    """Validate each station on its own, so one malformed station doesn't lose the rest."""
    stations = []
    for item in items:
        try:
            stations.append(_Station.model_validate(item))
        except ValidationError:
            continue
    if items and not stations:
        raise UpstreamError("pegelonline: unexpected response shape (no valid stations)")
    return stations


def _readings(stations: list[_Station], measure: str, timeseries: str) -> list[Reading]:
    readings = []
    for station in stations:
        for ts in station.timeseries:
            current = ts.current
            if ts.shortname != timeseries or current is None or current.value is None:
                continue
            if current.state in SKIPPED_STATES:
                continue
            location = None
            if station.latitude is not None and station.longitude is not None:
                location = Location(latitude=station.latitude, longitude=station.longitude)
            factor = UNITS.get(ts.unit)
            if factor is None:
                continue
            readings.append(
                Reading(
                    source=SOURCE_ID,
                    licence=LICENCE,
                    licence_url=LICENCE_URL,
                    station_id=station.uuid,
                    station_name=f"{station.longname} ({station.water.longname})",
                    location=location,
                    measure=measure,
                    unit="cm",
                    value=current.value * factor,
                    observed_at=current.timestamp,
                    note=ts.comment.short_description if ts.comment else None,
                )
            )
    return readings
