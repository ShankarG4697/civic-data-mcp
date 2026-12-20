"""Germany, GovData.de open-data catalogue (CKAN API). No API key needed.

Docs: https://www.govdata.de/suche/daten/govdata-metadatenkatalog
Each data provider sets its own licence, usually per file, so licences are collected per dataset.
Contact e-mail addresses in the metadata are deliberately not returned.
"""

import contextlib
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from civic_data_mcp.models import Dataset, DatasetSummary, Licence
from civic_data_mcp.ratelimit import TokenBucket
from civic_data_mcp.sources import UpstreamError, get_with_retry, parse

API_URL = "https://ckan.govdata.de/api/3/action"
MAX_RESULTS = 50

# DCAT-AP.de licence URIs seen in GovData -> readable name and licence text.
_DL_BY = Licence(
    name="Datenlizenz Deutschland Namensnennung 2.0", url="https://www.govdata.de/dl-de/by-2-0"
)
_DL_ZERO = Licence(
    name="Datenlizenz Deutschland Zero 2.0", url="https://www.govdata.de/dl-de/zero-2-0"
)
KNOWN_LICENCES = {
    "http://dcat-ap.de/def/licenses/dl-by-de/2.0": _DL_BY,
    "https://www.govdata.de/dl-de/by-2-0": _DL_BY,
    "http://dcat-ap.de/def/licenses/dl-zero-de/2.0": _DL_ZERO,
    "https://www.govdata.de/dl-de/zero-2-0": _DL_ZERO,
    "http://dcat-ap.de/def/licenses/cc-by/4.0": Licence(
        name="Creative Commons Attribution 4.0", url="https://creativecommons.org/licenses/by/4.0/"
    ),
    "http://dcat-ap.de/def/licenses/cc-zero": Licence(
        name="CC0 1.0 (public domain)", url="https://creativecommons.org/publicdomain/zero/1.0/"
    ),
    "http://dcat-ap.de/def/licenses/geonutz/20130319": Licence(
        name="GeoNutzV (German federal geodata use ordinance, 2013)",
        url="http://dcat-ap.de/def/licenses/geonutz/20130319",
    ),
    "http://dcat-ap.de/def/licenses/other-open": Licence(
        name="Other open licence", url="http://dcat-ap.de/def/licenses/other-open"
    ),
    "http://dcat-ap.de/def/licenses/other-closed": Licence(
        name="Other licence, not open", url="http://dcat-ap.de/def/licenses/other-closed"
    ),
}


# Wire format (CKAN package). Only the fields we use; contact e-mails are never read.
class _Resource(BaseModel):
    format: str | None = None  # often an EU file-type URI ending in e.g. "/CSV"
    license: str | None = None


class _Organization(BaseModel):
    title: str


class _Extra(BaseModel):
    key: str
    value: str | None = None


class _Package(BaseModel):
    name: str  # stable slug, used as our dataset id
    title: str
    notes: str | None = None
    license_id: str | None = None
    # When GovData last harvested the record (changes nightly), not when the data changed.
    metadata_modified: datetime | None = None
    extras: list[_Extra] = []  # "modified" here is the provider's own change date
    organization: _Organization | None = None
    resources: list[_Resource] = []


class _SearchResult(BaseModel):
    results: list[Any]  # packages validated one by one, see search()


class GovData:
    id = "govdata"

    def __init__(
        self, http: httpx.AsyncClient, bucket: TokenBucket | None = None, retries: int = 3
    ) -> None:
        self._http = http
        self._retries = retries
        # No published limit; the terms of use forbid excessive load.
        self._bucket = bucket or TokenBucket(capacity=2, refill_per_second=1.0)

    async def search(self, query: str, limit: int = 10, start: int = 0) -> list[DatasetSummary]:
        """Datasets matching `query`, best match first, skipping the first `start`.

        `limit` is capped at MAX_RESULTS.
        """
        if limit < 1 or start < 0:
            raise ValueError("limit must be >= 1 and start >= 0")
        rows = min(limit, MAX_RESULTS)
        params = {"q": query, "rows": str(rows)}
        if start:
            params["start"] = str(start)
        result = await self._action("package_search", params)
        found = parse(_SearchResult, result, "govdata package_search").results
        summaries = []
        for item in found:
            try:
                package = _Package.model_validate(item)
            except ValidationError:
                continue  # one malformed record must not lose the others
            summaries.append(DatasetSummary(**_fields(package)))
        if found and not summaries:
            raise UpstreamError(
                "govdata package_search: unexpected response shape (no valid records)"
            )
        return summaries

    async def describe(self, dataset_id: str) -> Dataset:
        result = await self._action("package_show", {"id": dataset_id})
        package = parse(_Package, result, "govdata package_show")
        formats = {_format(r.format) for r in package.resources}
        return Dataset(
            **_fields(package), description=package.notes, formats=sorted(formats - {""})
        )

    async def _action(self, action: str, params: dict[str, str]) -> Any:
        response = await get_with_retry(
            self._http, f"{API_URL}/{action}", self._bucket, params=params, retries=self._retries
        )
        try:
            body = response.json()
        except ValueError:
            body = None
        ok = isinstance(body, dict) and body.get("success") and body.get("result") is not None
        if not response.is_success or not ok:
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict):
                detail = error.get("message") or error.get("__type") or str(error)
            else:
                detail = "unexpected response body"
            raise UpstreamError(f"govdata {action}: HTTP {response.status_code}, {detail}")
        return body["result"]


def _fields(package: _Package) -> dict[str, Any]:
    return {
        "source": GovData.id,
        "id": package.name,
        "title": package.title,
        "publisher": package.organization.title if package.organization else None,
        "updated_at": _modified(package),
        "licences": _licences(package),
        "url": f"https://www.govdata.de/suche/daten/{package.name}",
    }


def _modified(package: _Package) -> datetime | None:
    """The provider's change date if it gives one, else GovData's harvest time. Naive times
    are taken as UTC."""
    extra = next((e.value for e in package.extras if e.key == "modified" and e.value), None)
    when = package.metadata_modified
    if extra:
        with contextlib.suppress(ValueError):
            when = datetime.fromisoformat(extra)
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when


# Resource "format" holds a file type, an EU file-type URI (".../file-type/CSV"), a MIME type
# ("text/csv") or free text. Keep the last path part, upper-cased; drop words that aren't formats.
NOT_FORMATS = {"", "DOWNLOAD", "LINK", "WEBSEITE", "WEBSITE"}


def _format(raw: str | None) -> str:
    name = (raw or "").strip().rstrip("/").rsplit("/", 1)[-1].upper()
    return "" if name in NOT_FORMATS else name


def _licences(package: _Package) -> list[Licence]:
    uris = [package.license_id, *(r.license for r in package.resources)]
    licences = (KNOWN_LICENCES.get(u, _unknown_licence(u)) for u in uris if u)
    return list(dict.fromkeys(licences))  # one entry per licence, first-seen order


def _unknown_licence(value: str) -> Licence:
    """Name it as given; link it only when it is a web address."""
    return Licence(name=value, url=value if value.startswith(("http://", "https://")) else None)
