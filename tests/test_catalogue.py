from datetime import UTC
from typing import Any

import httpx
import pytest

from civic_data_mcp.sources import Catalogue, UpstreamError, make_client
from civic_data_mcp.sources.data_gov_sg import DataGovSgCatalogue
from civic_data_mcp.sources.govdata import GovData

SG_ID = "d_000598f9f69718ffd6c77ae367a5d84f"


def mock(payload: Any, status: int = 200) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(status, json=payload))
    )


def test_satisfy_catalogue_protocol() -> None:
    catalogues: list[Catalogue] = [GovData(make_client()), DataGovSgCatalogue(make_client())]
    assert {c.id for c in catalogues} == {"govdata", "data.gov.sg"}


# GovData


@pytest.mark.vcr
async def test_govdata_search_recorded() -> None:
    async with make_client() as http:
        results = await GovData(http).search("pegel", limit=3)

    assert len(results) == 3
    for d in results:
        assert d.source == "govdata" and d.title and d.url.startswith("https://www.govdata.de/")
        assert d.updated_at is not None and d.updated_at.tzinfo == UTC


@pytest.mark.vcr
async def test_govdata_describe_recorded() -> None:
    async with make_client() as http:
        d = await GovData(http).describe("pegel")

    assert d.id == "pegel" and d.publisher and d.description
    assert d.licences and all(lic.name and lic.url for lic in d.licences)
    assert d.formats
    assert "@" not in d.model_dump_json()  # contact e-mails are never returned


def package(**overrides: Any) -> dict[str, Any]:
    p: dict[str, Any] = {
        "name": "pegel",
        "title": "Pegel",
        "license_id": "",
        "metadata_modified": "2026-12-19T16:07:50.618344",
        "extras": [{"key": "modified", "value": "2023-12-06"}],
        "organization": {"title": "Freistaat Sachsen"},
        "maintainer_email": "someone@example.org",
        "resources": [
            {
                "format": "http://publications.europa.eu/resource/authority/file-type/CSV",
                "license": "http://dcat-ap.de/def/licenses/dl-by-de/2.0",
            },
            {"format": "PDF", "license": "https://www.govdata.de/dl-de/by-2-0"},
            {"format": "csv", "license": "http://dcat-ap.de/def/licenses/other-closed"},
            {"format": "text/csv", "license": "urn:example:custom"},
            {"format": "Download", "license": None},
        ],
    }
    return p | overrides


async def test_govdata_collects_licences_per_dataset() -> None:
    d = await GovData(mock({"success": True, "result": package()}), retries=0).describe("pegel")
    assert [(lic.name, lic.url) for lic in d.licences] == [
        ("Datenlizenz Deutschland Namensnennung 2.0", "https://www.govdata.de/dl-de/by-2-0"),
        ("Other licence, not open", "http://dcat-ap.de/def/licenses/other-closed"),
        ("urn:example:custom", None),  # not a web address, so no link
    ]
    assert d.formats == ["CSV", "PDF"]  # case, MIME types and "Download" normalised


@pytest.mark.parametrize(
    ("extras", "expected"),
    [
        pytest.param(
            [{"key": "modified", "value": "2023-12-06"}],
            "2023-12-06T00:00:00+00:00",
            id="provider-date",
        ),
        pytest.param(
            [{"key": "modified", "value": "2023-12-06T10:00:00+01:00"}],
            "2023-12-06T09:00:00+00:00",
            id="provider-datetime",
        ),
        pytest.param(
            [{"key": "modified", "value": "soon"}],
            "2026-12-19T16:07:50.618344+00:00",
            id="invalid-falls-back",
        ),
        pytest.param([], "2026-12-19T16:07:50.618344+00:00", id="harvest-time-fallback"),
    ],
)
async def test_govdata_updated_at_prefers_provider_change_date(
    extras: list[dict[str, str]], expected: str
) -> None:
    d = await GovData(
        mock({"success": True, "result": package(extras=extras)}), retries=0
    ).describe("x")
    assert d.updated_at is not None and d.updated_at.isoformat() == expected
    assert "someone@example.org" not in d.model_dump_json()


@pytest.mark.parametrize(
    ("status", "body", "match"),
    [
        pytest.param(
            404,
            {"success": False, "error": {"__type": "Not Found Error", "message": "Nicht gefunden"}},
            "HTTP 404, Nicht gefunden",
            id="not-found",
        ),
        pytest.param(
            409,
            {"success": False, "error": {"__type": "Validation Error", "q": ["bad"]}},
            "HTTP 409, Validation Error",
            id="no-message",
        ),
        pytest.param(200, {"success": True}, "unexpected response body", id="no-result"),
        pytest.param(
            200,
            {"success": True, "result": {"title": None}},
            "unexpected response shape",
            id="bad-shape",
        ),
    ],
)
async def test_govdata_errors_raise_upstream_error(status: int, body: Any, match: str) -> None:
    with pytest.raises(UpstreamError, match=match):
        await GovData(mock(body, status), retries=0).describe("x")


async def test_govdata_search_skips_malformed_records() -> None:
    result = {"results": [package(name="good"), {"name": "bad", "title": None}]}
    found = await GovData(mock({"success": True, "result": result}), retries=0).search("x")
    assert [d.id for d in found] == ["good"]


async def test_govdata_search_limit_is_clamped() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["rows"])
        return httpx.Response(200, json={"success": True, "result": {"results": []}})

    gov = GovData(httpx.AsyncClient(transport=httpx.MockTransport(handler)), retries=0)
    await gov.search("x", limit=1000)
    assert seen == ["50"]
    with pytest.raises(ValueError, match="limit"):
        await gov.search("x", limit=0)


# data.gov.sg


@pytest.mark.vcr
async def test_sg_browse_recorded() -> None:
    async with make_client() as http:
        page = await DataGovSgCatalogue(http).browse(1)

    assert len(page) == 10
    for d in page:
        assert d.id.startswith("d_") and d.title and d.publisher
        assert [lic.name for lic in d.licences] == ["Singapore Open Data Licence v1.0"]


@pytest.mark.vcr
async def test_sg_describe_recorded() -> None:
    async with make_client() as http:
        d = await DataGovSgCatalogue(http).describe(SG_ID)

    assert d.id == SG_ID and d.title and d.formats == ["CSV"]
    assert d.url == f"https://data.gov.sg/datasets/{SG_ID}/view"


@pytest.mark.parametrize("bad", ["../datasets", "d_123", f"{SG_ID}/x", ""])
async def test_sg_describe_rejects_malformed_ids_before_any_request(bad: str) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    sg = DataGovSgCatalogue(httpx.AsyncClient(transport=httpx.MockTransport(fail)))
    with pytest.raises(ValueError, match=r"not a data\.gov\.sg dataset id"):
        await sg.describe(bad)


async def test_sg_browse_skips_malformed_entries_and_flags_deprecated() -> None:
    entries = [
        {"datasetId": SG_ID, "name": "Old", "isDeprecated": True},
        {"datasetId": "d_1", "name": None},
    ]
    page = await DataGovSgCatalogue(
        mock({"code": 0, "data": {"datasets": entries}}), retries=0
    ).browse()
    assert [(d.id, d.deprecated) for d in page] == [(SG_ID, True)]


async def test_all_entries_malformed_is_an_error_not_an_empty_result() -> None:
    sg_page = {"code": 0, "data": {"datasets": [{"datasetId": "d_1", "name": None}]}}
    with pytest.raises(UpstreamError, match="no valid entries"):
        await DataGovSgCatalogue(mock(sg_page), retries=0).browse()
    gov_result = {"success": True, "result": {"results": [{"name": "bad", "title": None}]}}
    with pytest.raises(UpstreamError, match="no valid records"):
        await GovData(mock(gov_result), retries=0).search("x")


async def test_sg_browse_rejects_page_zero() -> None:
    with pytest.raises(ValueError):
        await DataGovSgCatalogue(mock({})).browse(0)
