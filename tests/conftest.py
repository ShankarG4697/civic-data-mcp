import contextlib
import json
import re
from typing import Any

import pytest

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Catalogue metadata names public servants: contact name, phone, address, e-mail. Any field (or
# CKAN "extras" entry) with a name like these is redacted, also inside JSON nested in strings.
PERSONAL = re.compile(
    r"^(contact|maintainer|author)|email|phone|^tel|_tel$|street|address|postcode", re.I
)
REDACTED = "redacted"


def scrub(obj: Any) -> Any:
    """Redact personal data in a parsed JSON body, in place. Idempotent."""
    if isinstance(obj, dict):
        key = obj.get("key")
        if isinstance(key, str) and "value" in obj and PERSONAL.search(key):
            obj["value"] = REDACTED  # CKAN "extras" entry
        for k, v in obj.items():
            if PERSONAL.search(k) and v:
                obj[k] = REDACTED
            elif isinstance(v, str) and v.lstrip().startswith(("{", "[")):
                obj[k] = _scrub_nested(v)
            elif k != "value" or not (isinstance(key, str) and PERSONAL.search(key)):
                scrub(v)
    elif isinstance(obj, list):
        for item in obj:
            scrub(item)
    return obj


def _scrub_nested(text: str) -> str:
    try:
        inner = json.loads(text)
    except ValueError:
        return text
    before = json.dumps(inner, sort_keys=True)
    scrub(inner)
    return text if json.dumps(inner, sort_keys=True) == before else json.dumps(inner)


def _strip_request(request: Any) -> Any:
    request.headers = {}  # never record User-Agent, keys or cookies
    return request


def _strip_response(response: dict[str, Any]) -> dict[str, Any]:
    keep = {"content-type"}
    response["headers"] = {k: v for k, v in response["headers"].items() if k.lower() in keep}
    body = response["body"]["string"]
    try:
        text = body.decode() if isinstance(body, bytes) else body
    except UnicodeDecodeError:
        return response  # binary body: nothing to scrub
    with contextlib.suppress(ValueError):
        text = json.dumps(scrub(json.loads(text)), ensure_ascii=False)
    text = EMAIL.sub("redacted@example.invalid", text)
    response["body"]["string"] = text.encode() if isinstance(body, bytes) else text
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
