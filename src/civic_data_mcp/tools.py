"""MCP tools. Every tool is read-only: no tool writes to any upstream system.

Arguments are validated by their schema before a tool runs. Every response is capped: lists by a
`limit` argument (with the total count, so truncation is visible), long texts by MAX_TEXT.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Literal

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from civic_data_mcp.cache import Cached, TTLCache, fetch_cached, utcnow
from civic_data_mcp.models import Dataset, DatasetSummary, Location, Reading
from civic_data_mcp.sources import Source, UpstreamError, make_client
from civic_data_mcp.sources.data_gov_sg import DataGovSg, DataGovSgCatalogue
from civic_data_mcp.sources.govdata import GovData
from civic_data_mcp.sources.pegelonline import Pegelonline

log = logging.getLogger(__name__)
WARM = ("DE", "water_level")  # fetched in the background after start-up, see warm_up

# Reads public data from the internet; calling twice does no harm.
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
MAX_TEXT = 2000  # characters of a dataset description returned
# A reading counts as stale when older than this many update intervals, and never under the floor:
# upstream often publishes a few minutes late.
STALE_INTERVALS = 3
STALE_FLOOR = timedelta(minutes=30)
# Same for every reading of a source, so get_latest states them once, in the envelope.
PER_SOURCE = {"source", "licence", "licence_url"}

Country = Annotated[Literal["SG", "DE"], Field(description="SG: Singapore. DE: Germany.")]
Measure = Annotated[
    str,
    Field(
        max_length=50,
        description="A measure name from list_sources, e.g. rainfall_5min or water_level.",
    ),
]
NameFilter = Annotated[
    str | None,
    Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Case-insensitive part of a station name or id. German gauge names are in "
        "German, e.g. KÖLN for Cologne.",
    ),
]


@dataclass
class State:
    """Shared by all calls on one connection, so rate limits and the cache hold across calls.

    The SDK runs the lifespan once per connection. Over stdio that is once per process.
    """

    sources: dict[str, Source]  # by country
    sg_catalogue: DataGovSgCatalogue
    de_catalogue: GovData
    cache: TTLCache[list[Reading]] = field(default_factory=TTLCache)
    warming: asyncio.Task[None] | None = None  # the background fetch of WARM, while it runs

    async def fetch(self, country: str, measure: str) -> Cached[list[Reading]]:
        """Readings via the cache. A question about WARM waits for a running warm-up instead of
        starting a second full download."""
        if self.warming and (country, measure) == WARM:
            await asyncio.shield(self.warming)  # a cancelled question must not cancel it
        return await fetch_cached(self.cache, self.sources[country], measure)


async def warm_up(cache: TTLCache[list[Reading]], source: Source, measure: str) -> None:
    """Fill the cache for one measure. Logs a failure instead of raising: it is only a head start.

    PEGELONLINE returns every gauge in one call of about 2 s; warming it in the background means
    the first water-level question is answered from the cache.
    """
    try:
        await fetch_cached(cache, source, measure)
    except Exception as exc:
        log.warning("warm-up of %s %s failed: %s", source.id, measure, exc, exc_info=True)


def lifespan_with(
    make_http: Callable[[], httpx.AsyncClient], *, warm: bool = False
) -> Callable[[MCPServer], AbstractAsyncContextManager[State]]:
    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[State]:
        async with make_http() as http:
            state = State(
                sources={"SG": DataGovSg(http), "DE": Pegelonline(http)},
                sg_catalogue=DataGovSgCatalogue(http),
                de_catalogue=GovData(http),
            )
            if warm:  # started, not awaited: start-up never waits for upstream
                country, measure = WARM
                state.warming = asyncio.create_task(
                    warm_up(state.cache, state.sources[country], measure)
                )
            try:
                yield state
            finally:
                if state.warming:
                    state.warming.cancel()
                    with suppress(asyncio.CancelledError):
                        await state.warming  # done before the HTTP client closes

    return lifespan


@contextmanager
def _as_tool_errors() -> Iterator[None]:
    """Turn anticipated failures into ToolError, so the model reads the reason."""
    try:
        yield
    except (UpstreamError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def _state(ctx: Context) -> State:
    state = ctx.request_context.lifespan_context
    if not isinstance(state, State):
        raise TypeError("server lifespan did not provide State")
    return state


class SourceInfo(BaseModel):
    id: str
    country: str
    measures: dict[str, str]  # measure -> how often upstream updates it
    licence: str
    licence_url: str
    notice: str | None


class Station(BaseModel):
    id: str
    name: str | None
    location: Location | None


class StationList(BaseModel):
    source: str
    measure: str
    served_from_stale_cache: bool  # upstream refresh due or failed; the list may be old
    total: int  # stations matching the filter; `stations` holds at most `limit` of them
    stations: list[Station]


class LatestReading(BaseModel):
    """A Reading without source, licence and licence_url: LatestReadings states them once."""

    model_config = ConfigDict(extra="forbid")  # a field added to Reading must be added here too

    station_id: str
    station_name: str | None
    location: Location | None
    measure: str
    unit: str
    value: float
    observed_at: datetime  # UTC
    note: str | None
    age_minutes: float  # time since observation, when the response was made
    stale: bool  # older than `max_age_minutes` of LatestReadings


class LatestReadings(BaseModel):
    source: str
    measure: str
    licence: str
    licence_url: str
    notice: str | None  # caveat that applies to every reading, e.g. no warranty
    fetched_at: datetime  # when this server fetched the data from upstream
    served_from_stale_cache: bool  # upstream refresh due or failed; the data may be old
    max_age_minutes: float
    total: int  # readings matching the filter; `readings` holds at most `limit` of them
    readings: list[LatestReading]


class DatasetPage(BaseModel):
    source: str
    page: int
    datasets: list[DatasetSummary]


def _matches(reading: Reading, name: str | None) -> bool:
    if name is None:
        return True
    needle = name.casefold()
    return (
        needle in reading.station_id.casefold() or needle in (reading.station_name or "").casefold()
    )


def _minutes(delta: timedelta) -> float:
    return round(delta.total_seconds() / 60, 1)


def register(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY.model_copy(update={"open_world_hint": False}))
    def list_sources(ctx: Context) -> list[SourceInfo]:
        """List the data sources, their measures and how often each updates, with licences."""
        infos = []
        for country, source in _state(ctx).sources.items():
            infos.append(
                SourceInfo(
                    id=source.id,
                    country=country,
                    measures={
                        m: f"every {_minutes(source.update_intervals[m]):g} min"
                        for m in sorted(source.measures)
                    },
                    licence=source.licence,
                    licence_url=source.licence_url,
                    notice=source.notice,
                )
            )
        return infos

    @mcp.tool(annotations=READ_ONLY)
    async def list_stations(
        ctx: Context,
        country: Country,
        measure: Measure,
        name_contains: NameFilter = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
    ) -> StationList:
        """List the stations that currently report a measure in a country."""
        state = _state(ctx)
        source = state.sources[country]
        with _as_tool_errors():
            cached = await state.fetch(country, measure)
        stations = {
            r.station_id: Station(id=r.station_id, name=r.station_name, location=r.location)
            for r in cached.value
            if _matches(r, name_contains)
        }
        found = sorted(stations.values(), key=lambda s: (s.name or s.id).casefold())
        return StationList(
            source=source.id,
            measure=measure,
            served_from_stale_cache=cached.stale,
            total=len(found),
            stations=found[:limit],
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_latest(
        ctx: Context,
        country: Country,
        measure: Measure,
        name_contains: NameFilter = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> LatestReadings:
        """Latest readings of a measure, with source, licence, age and a stale flag.

        Filter by station with name_contains (see list_stations). Values are as published by the
        source; check `notice` and each reading's `note` before relying on them.
        """
        state = _state(ctx)
        source = state.sources[country]
        with _as_tool_errors():
            cached = await state.fetch(country, measure)
        max_age = max(STALE_INTERVALS * source.update_intervals[measure], STALE_FLOOR)
        now = utcnow()
        found = [r for r in cached.value if _matches(r, name_contains)]
        found.sort(key=lambda r: (r.station_name or r.station_id).casefold())
        return LatestReadings(
            source=source.id,
            measure=measure,
            licence=source.licence,
            licence_url=source.licence_url,
            notice=source.notice,
            fetched_at=cached.fetched_at,
            served_from_stale_cache=cached.stale,
            max_age_minutes=_minutes(max_age),
            total=len(found),
            readings=[
                LatestReading(
                    **r.model_dump(exclude=PER_SOURCE),
                    age_minutes=_minutes(r.age(now)),
                    stale=r.is_stale(max_age, now),
                )
                for r in found[:limit]
            ],
        )

    @mcp.tool(annotations=READ_ONLY)
    async def search_datasets(
        ctx: Context,
        country: Country,
        query: Annotated[
            str | None,
            Field(
                default=None,
                min_length=1,
                max_length=200,
                description="Keywords. Germany only: Singapore's API has no keyword search, so "
                "leave it out and browse SG by page.",
            ),
        ] = None,
        page: Annotated[int, Field(ge=1, le=1000)] = 1,
        limit: Annotated[
            int,
            Field(
                ge=1,
                le=10,
                description="Datasets per page, Germany only. Singapore pages always hold 10.",
            ),
        ] = 10,
    ) -> DatasetPage:
        """Find datasets in a country's open-data catalogue (data.gov.sg or GovData).

        Each result has its licences. Pass a result's id to describe_dataset for details.
        """
        state = _state(ctx)
        with _as_tool_errors():
            if country == "SG":
                if query is not None:
                    raise ValueError(
                        "data.gov.sg has no keyword search in its public API; leave out the "
                        "query and browse page by page (10 datasets per page)."
                    )
                found = await state.sg_catalogue.browse(page)
                source = state.sg_catalogue.id
            else:
                if query is None:
                    raise ValueError("query is required for DE (GovData)")
                found = await state.de_catalogue.search(query, limit, start=(page - 1) * limit)
                source = state.de_catalogue.id
        # SG pages are upstream's fixed pages of 10: cutting them would skip datasets between pages.
        return DatasetPage(source=source, page=page, datasets=found)

    @mcp.tool(annotations=READ_ONLY)
    async def describe_dataset(
        ctx: Context,
        country: Country,
        dataset_id: Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                pattern=r"^[A-Za-z0-9_-]+$",
                description="A dataset id from search_datasets.",
            ),
        ],
    ) -> Dataset:
        """One dataset's metadata: title, publisher, last change, formats and its licences."""
        state = _state(ctx)
        catalogue = state.sg_catalogue if country == "SG" else state.de_catalogue
        with _as_tool_errors():
            dataset = await catalogue.describe(dataset_id)
        if dataset.description and len(dataset.description) > MAX_TEXT:
            dataset = dataset.model_copy(
                update={"description": dataset.description[:MAX_TEXT] + " […]"}
            )
        return dataset


def build_server(
    make_http: Callable[[], httpx.AsyncClient] = make_client, *, warm: bool = False
) -> MCPServer:
    """The server, with its tools. Tests pass `make_http` to replace the network.

    `warm` fills the water-level cache in the background after start-up. Off by default, so tests
    never warm up; the entry point turns it on.
    """
    mcp = MCPServer(
        "civic-data-mcp",
        instructions="Read-only access to public civic open data: Singapore weather and air "
        "quality, German river water levels, and both countries' dataset catalogues. Always "
        "show the source and licence, and say when a reading is stale.",
        lifespan=lifespan_with(make_http, warm=warm),
    )
    register(mcp)
    return mcp
