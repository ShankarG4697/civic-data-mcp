"""Common data model every source is normalised into."""

from datetime import UTC, datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator


class Location(BaseModel):
    model_config = ConfigDict(frozen=True)

    latitude: float
    longitude: float


class Reading(BaseModel):
    """One measured value at one station and time, from any source."""

    model_config = ConfigDict(frozen=True)

    source: str  # source id, e.g. "data.gov.sg"
    licence: str  # licence name the data is published under
    licence_url: str  # link required for attribution
    station_id: str
    station_name: str | None = None
    location: Location | None = None
    measure: str  # e.g. "air_temperature", "rainfall", "pm25", "water_level"
    unit: str  # e.g. "°C", "mm", "µg/m³"
    value: float
    observed_at: AwareDatetime  # when the source says it was measured, stored in UTC
    note: str | None = None  # upstream caveat for this reading, e.g. "maintenance, values wrong"

    @field_validator("observed_at")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    def age(self, now: datetime | None = None) -> timedelta:
        """Time since the reading was taken. `now` must be timezone-aware."""
        now = now or datetime.now(UTC)
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return now - self.observed_at

    def is_stale(self, max_age: timedelta, now: datetime | None = None) -> bool:
        """True when older than `max_age`. The week 2 cache picks `max_age` per measure."""
        return self.age(now) > max_age


class Licence(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    url: str | None = None  # licence text, or the licence URI when no text link is known


class DatasetSummary(BaseModel):
    """One dataset in an open-data catalogue."""

    model_config = ConfigDict(frozen=True)

    source: str  # catalogue id, e.g. "govdata"
    id: str  # pass to the catalogue's describe()
    title: str
    publisher: str | None = None
    updated_at: AwareDatetime | None = None  # stored in UTC
    licences: list[Licence]  # per dataset; empty when the catalogue states none
    url: str  # the dataset's page on the catalogue website
    deprecated: bool = False  # the catalogue marks it as superseded or no longer maintained

    @field_validator("updated_at")
    @classmethod
    def _to_utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value else None


class Dataset(DatasetSummary):
    description: str | None = None
    formats: list[str] = []  # e.g. ["CSV", "PDF"]
