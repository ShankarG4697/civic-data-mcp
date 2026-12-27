"""The MCP tools, called through an in-process MCP client over a fake network.

The adapters' contracts with the real APIs are covered by the recorded tests; these check what
the tools add: argument validation, filtering, caps, freshness and error reporting.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from mcp.client import Client
from mcp.types import CallToolResult

from civic_data_mcp.cache import TTLCache, fetch_cached
from civic_data_mcp.models import Reading
from civic_data_mcp.sources.pegelonline import Pegelonline
from civic_data_mcp.tools import MAX_TEXT, build_server, warm_up

SG_ID = "d_000598f9f69718ffd6c77ae367a5d84f"
Handler = Callable[[httpx.Request], httpx.Response]


def iso(minutes_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()


def sg_rainfall() -> dict[str, Any]:
    stations = [("S1", "Changi"), ("S2", "Ang Mo Kio"), ("S3", "Clementi")]
    return {
        "code": 0,
        "data": {
            "stations": [
                {"id": i, "name": n, "location": {"latitude": 1.3, "longitude": 103.8}}
                for i, n in stations
            ],
            "readings": [
                {"timestamp": iso(2), "data": [{"stationId": i, "value": 0.2} for i, _ in stations]}
            ],
            "readingUnit": "mm",
        },
    }


def gauge(uuid: str, name: str, minutes_ago: float, **ts: Any) -> dict[str, Any]:
    return {
        "uuid": uuid,
        "longname": name,
        "water": {"longname": "RHEIN"},
        "latitude": 50.9,
        "longitude": 6.9,
        "timeseries": [
            {
                "shortname": "W",
                "unit": "cm",
                "currentMeasurement": {"timestamp": iso(minutes_ago), "value": 312.0},
                **ts,
            }
        ],
    }


def pegel() -> list[dict[str, Any]]:  # built per request, so ages are relative to the call
    return [
        gauge("u1", "KÖLN", 10),
        gauge("u2", "BONN", 120, comment={"shortDescription": "Wartungsarbeiten"}),
        gauge("u3", "DÜSSELDORF", 5),
    ]


SG_DATASET = {
    "datasetId": SG_ID,
    "name": "Rainfall",
    "description": "x" * (MAX_TEXT + 500),
    "format": "CSV",
    "lastUpdatedAt": "2026-12-01T00:00:00+08:00",
    "managedBy": "Meteorological Service Singapore",
}
GOV_PACKAGE = {
    "name": "pegel",
    "title": "Pegel",
    "notes": "Water levels",
    "license_id": "http://dcat-ap.de/def/licenses/dl-zero-de/2.0",
    "organization": {"title": "WSV"},
    "resources": [{"format": "CSV"}],
}


def fake_upstream(requests: list[httpx.Request]) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.endswith("/rainfall"):
            return httpx.Response(200, json=sg_rainfall())
        if path.endswith("/stations.json"):
            return httpx.Response(200, json=pegel())
        if path.endswith("/datasets"):
            return httpx.Response(200, json={"code": 0, "data": {"datasets": [SG_DATASET] * 3}})
        if path.endswith("/metadata"):
            return httpx.Response(200, json={"code": 0, "data": SG_DATASET})
        if path.endswith("/package_search"):
            return httpx.Response(200, json={"success": True, "result": {"results": [GOV_PACKAGE]}})
        if path.endswith("/package_show"):
            return httpx.Response(200, json={"success": True, "result": GOV_PACKAGE})
        return httpx.Response(404, json={"code": 404, "errorMsg": "not found"})

    return handle


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def server(requests: list[httpx.Request]) -> Any:
    handler = fake_upstream(requests)
    return build_server(lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def call(server: Any, tool: str, **args: Any) -> CallToolResult:
    async with Client(server) as client:
        return await client.call_tool(tool, args)


async def ok(server: Any, tool: str, **args: Any) -> Any:
    result = await call(server, tool, **args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def error_text(result: CallToolResult) -> str:
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


async def test_every_tool_is_read_only(server: Any) -> None:
    async with Client(server) as client:
        tools = (await client.list_tools()).tools

    names = {t.name for t in tools}
    assert names == {
        "list_sources",
        "list_stations",
        "get_latest",
        "search_datasets",
        "describe_dataset",
    }
    for t in tools:
        assert t.annotations is not None
        assert t.annotations.read_only_hint and not t.annotations.destructive_hint


async def test_list_sources_has_measures_licences_and_notice(
    server: Any, requests: list[httpx.Request]
) -> None:
    sources = {s["id"]: s for s in (await ok(server, "list_sources"))["result"]}

    assert set(sources) == {"data.gov.sg", "pegelonline"}
    assert sources["data.gov.sg"]["measures"]["pm25"] == "every 60 min"
    assert sources["pegelonline"]["measures"] == {"water_level": "every 15 min"}
    assert sources["pegelonline"]["notice"] and sources["pegelonline"]["licence_url"]
    assert not requests  # answered without touching the network


async def test_get_latest_reports_source_licence_age_and_stale(server: Any) -> None:
    out = await ok(server, "get_latest", country="DE", measure="water_level")

    assert out["source"] == "pegelonline" and out["licence"] and out["notice"]
    assert out["max_age_minutes"] == 45  # 3 x 15 min
    assert not out["served_from_stale_cache"]
    by_name = {r["station_name"]: r for r in out["readings"]}
    koeln, bonn = by_name["KÖLN (RHEIN)"], by_name["BONN (RHEIN)"]
    assert koeln["value"] == 312.0 and koeln["unit"] == "cm"
    assert 9 < koeln["age_minutes"] < 12 and not koeln["stale"]
    assert bonn["stale"] and bonn["note"] == "Wartungsarbeiten"


async def test_get_latest_states_source_and_licence_once(server: Any) -> None:
    out = await ok(server, "get_latest", country="SG", measure="rainfall_5min")

    assert out["source"] == "data.gov.sg"
    assert out["licence"] == "Singapore Open Data Licence v1.0" and out["licence_url"]
    assert out["readings"]
    for r in out["readings"]:
        assert not {"source", "licence", "licence_url"} & r.keys()


async def test_get_latest_filters_by_name_and_caps_the_list(server: Any) -> None:
    koeln = await ok(
        server, "get_latest", country="DE", measure="water_level", name_contains="köln"
    )
    capped = await ok(server, "get_latest", country="SG", measure="rainfall_5min", limit=2)

    assert [r["station_name"] for r in koeln["readings"]] == ["KÖLN (RHEIN)"]
    assert koeln["total"] == 1
    assert capped["total"] == 3 and len(capped["readings"]) == 2
    assert capped["max_age_minutes"] == 30  # the floor, not 3 x 5 min


async def test_list_stations_sorted_with_total(server: Any, requests: list[httpx.Request]) -> None:
    args = {"country": "SG", "measure": "rainfall_5min"}
    async with Client(server) as client:  # state lives per connection, as over stdio
        out = (await client.call_tool("list_stations", {**args, "limit": 2})).structured_content
        again = (await client.call_tool("list_stations", args)).structured_content
    assert out is not None and again is not None

    assert out["total"] == 3 and not out["served_from_stale_cache"]
    assert [s["name"] for s in out["stations"]] == ["Ang Mo Kio", "Changi"]
    assert len(again["stations"]) == 3
    assert len(requests) == 1  # second call served from the cache


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"country": "SG", "measure": "water_level"}, "unknown measure"),
        ({"country": "FR", "measure": "rainfall_5min"}, "country"),
        ({"country": "SG", "measure": "rainfall_5min", "limit": 201}, "limit"),
        ({"country": "SG", "measure": "rainfall_5min", "name_contains": ""}, "name_contains"),
    ],
)
async def test_bad_arguments_are_reported(
    server: Any, requests: list[httpx.Request], args: dict[str, Any], message: str
) -> None:
    assert message in error_text(await call(server, "list_stations", **args))
    assert not requests  # rejected before any upstream call


async def test_upstream_failure_is_a_tool_error(requests: list[httpx.Request]) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"code": 404, "errorMsg": "gone"})

    server = build_server(lambda: httpx.AsyncClient(transport=httpx.MockTransport(broken)))
    text = error_text(await call(server, "get_latest", country="SG", measure="rainfall_5min"))

    assert "data.gov.sg rainfall: HTTP 404" in text


async def test_search_datasets_sg_browses_and_rejects_keywords(server: Any) -> None:
    page = await ok(server, "search_datasets", country="SG", page=2, limit=2)
    text = error_text(await call(server, "search_datasets", country="SG", query="rain"))

    assert page["source"] == "data.gov.sg" and page["page"] == 2
    assert len(page["datasets"]) == 3  # the whole upstream page; limit is for DE only
    assert page["datasets"][0]["licences"][0]["name"] == "Singapore Open Data Licence v1.0"
    assert "no keyword search" in text


async def test_search_datasets_de_pages_by_offset(
    server: Any, requests: list[httpx.Request]
) -> None:
    out = await ok(server, "search_datasets", country="DE", query="pegel", page=3, limit=5)
    text = error_text(await call(server, "search_datasets", country="DE"))

    assert out["source"] == "govdata" and out["datasets"][0]["id"] == "pegel"
    assert out["datasets"][0]["licences"]
    assert requests[0].url.params["start"] == "10"
    assert requests[0].url.params["rows"] == "5"
    assert "query is required" in text


async def test_describe_dataset_truncates_description(server: Any) -> None:
    sg = await ok(server, "describe_dataset", country="SG", dataset_id=SG_ID)
    de = await ok(server, "describe_dataset", country="DE", dataset_id="pegel")

    assert len(sg["description"]) <= MAX_TEXT + 5 and sg["description"].endswith("[…]")
    assert sg["licences"] and sg["formats"] == ["CSV"]
    assert de["licences"] and de["description"] == "Water levels"


@pytest.mark.parametrize(
    ("country", "dataset_id"), [("DE", "../../etc"), ("DE", "a b"), ("SG", "not-an-id")]
)
async def test_describe_dataset_rejects_bad_ids(
    server: Any, requests: list[httpx.Request], country: str, dataset_id: str
) -> None:
    result = await call(server, "describe_dataset", country=country, dataset_id=dataset_id)

    assert result.is_error
    assert not requests


async def test_warm_up_fills_the_cache(requests: list[httpx.Request]) -> None:
    cache: TTLCache[list[Reading]] = TTLCache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake_upstream(requests))) as http:
        source = Pegelonline(http)
        await warm_up(cache, source, "water_level")
        hit = await fetch_cached(cache, source, "water_level")
    assert len(hit.value) == 3
    assert len(requests) == 1  # the question was answered from the warmed cache


async def test_failed_warm_up_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    down = httpx.MockTransport(lambda _: httpx.Response(404, json={"message": "gone"}))
    async with httpx.AsyncClient(transport=down) as http:
        await warm_up(TTLCache(), Pegelonline(http, retries=0), "water_level")
    assert "warm-up of pegelonline water_level failed" in caplog.text


async def test_start_up_does_not_wait_for_warm_up() -> None:
    started = asyncio.Event()

    async def never_answers(_: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    server = build_server(
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(never_answers)), warm=True
    )
    async with Client(server) as client:
        result = await client.call_tool("list_sources", {})
        await asyncio.wait_for(started.wait(), 1)  # the warm-up is running in the background
    assert not result.is_error  # answered while upstream hung; closing cancelled the warm-up


async def test_question_during_warm_up_waits_for_it() -> None:
    gate = asyncio.Event()
    requests: list[httpx.Request] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        await gate.wait()
        return httpx.Response(200, json=pegel())

    server = build_server(lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)), warm=True)
    async with Client(server) as client:
        question = asyncio.create_task(
            client.call_tool("get_latest", {"country": "DE", "measure": "water_level"})
        )
        await asyncio.sleep(0.05)  # the question arrives while the warm-up is downloading
        gate.set()
        result = await question
    assert not result.is_error
    assert len(requests) == 1  # answered from the warm-up's download, not a second one
