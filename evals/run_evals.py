"""Live evals: start the server exactly as Claude Desktop does, call every tool over stdio
against the real APIs, check each answer and time each call. Prints a markdown report.

    uv run python evals/run_evals.py > evals/last-run.md

Not part of pytest: it needs the network and real data changes from run to run.
"""

import asyncio
import json
import shutil
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

REPO = Path(__file__).resolve().parent.parent
WARM_REPEATS = 5
Check = Callable[[Any], str | None]  # returns why it failed, or None


@dataclass
class Result:
    case: str
    tool: str
    ok: bool
    ms: float
    size: int  # bytes of the response text the model reads
    detail: str


def text_of(result: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


async def run_case(
    client: Client, case: str, tool: str, args: dict[str, Any], check: Check, *, error: bool = False
) -> Result:
    start = time.perf_counter()
    body = ""
    try:
        result = await client.call_tool(tool, args)
        body = text_of(result)
        if error:
            why = None if result.is_error else "expected an error, got data"
            why = why or check(body)
        elif result.is_error:
            why = f"tool error: {body[:120]}"
        else:
            why = check(result.structured_content)
    except Exception as exc:  # one broken case must not lose the report
        why = f"crashed: {exc!r}"[:200]
    ms = (time.perf_counter() - start) * 1000
    return Result(case, tool, why is None, ms, len(body.encode()), why or "")


def expect(cond: bool, why: str) -> str | None:
    return None if cond else why


def readings_ok(lo: float, hi: float, unit: str, min_total: int = 1) -> Check:
    def check(out: Any) -> str | None:
        rs = out["readings"]
        if out["total"] < min_total or not rs:
            return f"only {out['total']} readings"
        if not out["licence"] or not out["licence_url"]:
            return "missing licence"
        bad = [r["value"] for r in rs if not lo <= r["value"] <= hi]
        if bad:
            return f"values out of range {lo}-{hi}: {bad[:3]}"
        if {r["unit"] for r in rs} != {unit}:
            return f"unit {set(r['unit'] for r in rs)} != {unit}"
        stale = sum(r["stale"] for r in rs)
        return expect(stale < len(rs), f"all {len(rs)} readings stale")

    return check


async def main() -> None:
    uv = shutil.which("uv") or "uv"
    params = StdioServerParameters(
        command=uv, args=["--directory", str(REPO), "run", "civic-data-mcp"]
    )
    results: list[Result] = []
    warm: list[float] = []

    t0 = time.perf_counter()
    async with Client(params) as client:
        startup_ms = (time.perf_counter() - t0) * 1000
        tools = (await client.list_tools()).tools
        all_read_only = all(t.annotations and t.annotations.read_only_hint for t in tools)

        cases: list[tuple[str, str, dict[str, Any], Check, bool]] = [
            (
                "sources listed",
                "list_sources",
                {},
                lambda o: (
                    expect(len(o["result"]) == 2, f"{len(o['result'])} sources")
                    or expect(
                        sum(len(s["measures"]) for s in o["result"]) == 7, "expected 7 measures"
                    )
                ),
                False,
            ),
            (
                "SG rain now",
                "get_latest",
                {"country": "SG", "measure": "rainfall_5min"},
                readings_ok(0, 100, "mm", min_total=20),
                False,
            ),
            (
                "SG temperature plausible",
                "get_latest",
                {"country": "SG", "measure": "air_temperature"},
                readings_ok(15, 40, "°C"),
                False,
            ),
            (
                "SG PM2.5 five regions",
                "get_latest",
                {"country": "SG", "measure": "pm25"},
                lambda o: (
                    expect(o["total"] == 5, f"{o['total']} regions")
                    or readings_ok(0, 500, "µg/m³")(o)
                ),
                False,
            ),
            (
                "Rhine at Cologne",
                "get_latest",
                {"country": "DE", "measure": "water_level", "name_contains": "KÖLN"},
                lambda o: (
                    expect(o["total"] == 1, f"{o['total']} matches for KÖLN")
                    or expect(bool(o["notice"]), "no-warranty notice missing")
                    or readings_ok(0, 1500, "cm")(o)
                ),
                False,
            ),
            (
                "DE gauges listed and capped",
                "list_stations",
                {"country": "DE", "measure": "water_level", "limit": 200},
                lambda o: (
                    expect(o["total"] > 200, f"only {o['total']} gauges")
                    or expect(len(o["stations"]) == 200, "limit not applied")
                ),
                False,
            ),
            (
                "GovData search has licences",
                "search_datasets",
                {"country": "DE", "query": "pegel", "limit": 5},
                lambda o: (
                    expect(len(o["datasets"]) == 5, f"{len(o['datasets'])} results")
                    or expect(all(d["licences"] for d in o["datasets"]), "a result has no licence")
                ),
                False,
            ),
            (
                "SG catalogue browse",
                "search_datasets",
                {"country": "SG"},
                lambda o: expect(len(o["datasets"]) == 10, f"{len(o['datasets'])} datasets"),
                False,
            ),
            (
                "GovData describe",
                "describe_dataset",
                {"country": "DE", "dataset_id": "pegel"},
                lambda o: (
                    expect(bool(o["licences"]) and bool(o["publisher"]), "no licence/publisher")
                    or expect(len(o.get("description") or "") <= 2005, "description not capped")
                ),
                False,
            ),
            (
                "SG keyword search refused",
                "search_datasets",
                {"country": "SG", "query": "rain"},
                lambda t: expect("no keyword search" in t, "reason not given"),
                True,
            ),
            (
                "unknown measure refused",
                "get_latest",
                {"country": "DE", "measure": "rainfall_5min"},
                lambda t: expect("unknown measure" in t, "reason not given"),
                True,
            ),
            (
                "bad dataset id refused",
                "describe_dataset",
                {"country": "DE", "dataset_id": "../../etc/passwd"},
                # rejected by the argument schema, before any upstream call
                lambda t: expect("should match pattern" in t, "not rejected by the id pattern"),
                True,
            ),
            (
                "over-limit refused",
                "list_stations",
                {"country": "SG", "measure": "pm25", "limit": 500},
                lambda t: expect("less than or equal to 200" in t, "not rejected by the limit"),
                True,
            ),
        ]
        for case, tool, args, check, error in cases:
            results.append(await run_case(client, case, tool, args, check, error=error))

        # Cached answers: the same question again within the update interval.
        for _ in range(WARM_REPEATS):
            r = await run_case(
                client,
                "cached",
                "get_latest",
                {"country": "DE", "measure": "water_level", "name_contains": "KÖLN"},
                lambda o: None,
            )
            warm.append(r.ms)

    passed = sum(r.ok for r in results)
    print(f"## Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC\n")
    print(f"- Server start to ready (spawn, initialize): {startup_ms:.0f} ms")
    print(f"- Tools listed: {len(tools)}, all read-only: {all_read_only}")
    print(f"- Cases passed: **{passed}/{len(results)}**")
    print(
        f"- Cached repeat (KÖLN, {WARM_REPEATS}x): median {statistics.median(warm):.0f} ms, "
        f"max {max(warm):.0f} ms\n"
    )
    print("| Case | Tool | Result | Latency (ms) | Response (bytes) | Detail |")
    print("| --- | --- | --- | ---: | ---: | --- |")
    for r in results:
        detail = json.dumps(r.detail)[1:-1] if r.detail else ""
        print(
            f"| {r.case} | `{r.tool}` | {'pass' if r.ok else 'FAIL'} | {r.ms:.0f} | {r.size} "
            f"| {detail} |"
        )
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
