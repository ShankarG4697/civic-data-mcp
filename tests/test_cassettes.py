"""Every recorded response must be free of request headers and personal data."""

import copy
import json
from pathlib import Path

import pytest
import yaml

from tests.conftest import EMAIL, scrub

CASSETTES = sorted((Path(__file__).parent / "cassettes").rglob("*.yaml"))


@pytest.mark.parametrize("path", CASSETTES, ids=lambda p: p.stem)
def test_cassette_holds_no_headers_or_personal_data(path: Path) -> None:
    cassette = yaml.safe_load(path.read_text(encoding="utf-8"))
    for interaction in cassette["interactions"]:
        assert interaction["request"]["headers"] == {}
        assert set(interaction["response"]["headers"]) <= {"content-type"}
        body = interaction["response"]["body"]["string"]
        emails = [e for e in EMAIL.findall(body) if not e.endswith("@example.invalid")]
        assert emails == []
        try:
            parsed = json.loads(body)
        except ValueError:
            continue
        assert scrub(copy.deepcopy(parsed)) == parsed  # nothing left to redact
