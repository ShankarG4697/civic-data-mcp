"""Common data model every source is normalised into."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Observation(BaseModel):
    """One measured value at one place and time, from any source."""

    model_config = ConfigDict(frozen=True)

    source: str  # source id, e.g. "data.gov.sg" or "pegelonline"
    country: str  # ISO 3166-1 alpha-2, e.g. "SG", "DE"
    station_id: str
    station_name: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    parameter: str  # e.g. "air_temperature", "pm25", "water_level"
    value: float
    unit: str
    observed_at: datetime  # when the source says it was measured
    fetched_at: datetime  # when we retrieved it, for freshness reporting
