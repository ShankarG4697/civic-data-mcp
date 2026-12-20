from typing import Any

import pytest


def _strip_request(request: Any) -> Any:
    request.headers = {}  # never record User-Agent, keys or cookies
    return request


def _strip_response(response: dict[str, Any]) -> dict[str, Any]:
    keep = {"content-type"}
    response["headers"] = {k: v for k, v in response["headers"].items() if k.lower() in keep}
    return response


@pytest.fixture(scope="module")
def vcr_config() -> dict[str, Any]:
    # CI replays cassettes only (record mode "none" by default). Re-record with
    # `uv run pytest --record-mode=rewrite`.
    return {
        "before_record_request": _strip_request,
        "before_record_response": _strip_response,
        "decode_compressed_response": True,
    }
