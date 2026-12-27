# civic-data-mcp

[![CI](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml)

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server that lets AI
assistants such as Claude answer questions from live public open data, and say where each answer
came from, under which licence, and how old it is.

- **Singapore** ([data.gov.sg](https://data.gov.sg)): real-time air temperature, rainfall,
  humidity, wind speed and direction, and PM2.5, plus the national dataset catalogue.
- **Germany**: current water levels at federal waterway gauges from
  [PEGELONLINE](https://www.pegelonline.wsv.de), and the [GovData](https://www.govdata.de)
  dataset catalogue.
- **Netherlands**: planned.

Every source is public and needs no API key. The server never writes to any upstream system.

## Quickstart

Needs [uv](https://docs.astral.sh/uv/), which installs Python 3.13 if needed. One command, no
clone:

```sh
uvx --from git+https://github.com/ShankarG4697/civic-data-mcp civic-data-mcp
```

It serves MCP over stdio, so it waits silently for a client. Try it in
[MCP Inspector](https://github.com/modelcontextprotocol/inspector) (needs Node.js):

```sh
npx @modelcontextprotocol/inspector uvx --from git+https://github.com/ShankarG4697/civic-data-mcp civic-data-mcp
```

Or from a clone:

```sh
git clone https://github.com/ShankarG4697/civic-data-mcp.git
cd civic-data-mcp
uv sync
npx @modelcontextprotocol/inspector uv run civic-data-mcp            # web UI
npx @modelcontextprotocol/inspector --cli uv run civic-data-mcp --method tools/call \
  --tool-name get_latest --tool-arg country=DE --tool-arg measure=water_level \
  --tool-arg name_contains=KÖLN
```

### Claude Desktop

Open Claude Desktop's config file (Settings, Developer, Edit Config):

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Add this entry, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "civic-data": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/civic-data-mcp", "run", "civic-data-mcp"]
    }
  }
}
```

Replace `/absolute/path/to/civic-data-mcp` with the folder you cloned. If the file already has
an `mcpServers` object, add `"civic-data"` inside it. If Claude Desktop reports that `uv` is not
found, set `"command"` to the full path that `which uv` (macOS) or `where uv` (Windows) prints.

Then ask, for example: *"Is it raining in Singapore right now?"* or *"What is the Rhine's water
level at Cologne?"*

## Tools

All tools are annotated read-only. Arguments are checked against their schema before any upstream
call, and every list is capped by a `limit` argument, with the total count so a cut-off is
visible.

| Tool | What it returns |
| --- | --- |
| `list_sources` | Each source, its measures and how often they update, its licence and any caveat. |
| `list_stations` | Stations reporting a measure in a country, optionally filtered by name. |
| `get_latest` | Latest readings, with source and licence stated once; each reading has its observation time, age in minutes and a stale flag. |
| `search_datasets` | Datasets in a country's catalogue, each with its licences. Germany: keyword search. Singapore: browse by page. |
| `describe_dataset` | One dataset: publisher, last change, formats, licences, description (capped at 2000 characters). |

German gauge names are in German: Cologne is `KÖLN`, Munich is `MÜNCHEN`.

## The engineering

**One format across countries.** Each source has one adapter module that validates the raw
response with Pydantic and converts it to one `Reading` model: station, location, measure, unit,
value, observation time in UTC, source and licence. Units are normalised (`deg C` to `°C`, gauge
metres to centimetres). Gauges that measure against sea level instead of the gauge zero are
skipped, so all water levels compare. Adding a country means adding one adapter; the tools do not
change.

**Rate limiting.** Each source owns an async rate limiter sized to its API's limit. data.gov.sg's
real-time API allows 6 keyless calls per 10 seconds; its limiter lets at most 6 calls start in any
sliding 11-second window, a second of margin for network delay. Retries count too. Sources with no
published limit get a gentle token bucket.

**Cache and freshness.** Readings are cached in memory for the source's update interval (1 minute
for Singapore weather, 5 for rainfall, 15 for water levels, 60 for PM2.5), so repeat questions
cost no upstream calls. Every reading reports its age, and is flagged stale when older than three
update intervals (at least 30 minutes). If upstream fails, the last good answer is served and
marked as coming from a stale cache, rather than an error. After start-up the server fetches all
German gauges once in the background (about 2 s), so the first water-level question is answered
from the cache; start-up does not wait for it, and a failed warm-up is only logged. Set
`CIVIC_DATA_MCP_WARM_UP=0` (or `false`, `no`, `off`) to turn it off.

**Retries.** Timeouts, network errors, 429 and 5xx are retried with exponential backoff and
jitter, honouring `Retry-After`, within a 45-second deadline. Other errors fail at once with a
message the model can read.

**Recorded contract tests.** Tests replay real API responses recorded with
[pytest-recording](https://github.com/kiwicom/pytest-recording) (`tests/cassettes/`), so CI never
calls a live API but still checks the adapters against the real response shapes. Several shapes
are undocumented, and were taken from live calls. Re-record with
`uv run pytest --record-mode=rewrite`. A further test launches the installed server over stdio,
as Claude Desktop does.

**Personal-data scrubbing.** Catalogue metadata names public servants (contact names, phone
numbers, addresses, e-mails). The server never reads those fields. Recording strips all request
headers and every response header except `content-type`, and redacts personal fields, including
inside JSON nested in strings. A test fails if any cassette holds an e-mail address or an
unredacted personal field.

**Checks.** `ruff` (format and lint), `mypy --strict` and `pytest` run in CI on every push and pull
request. `master` is protected: changes land through pull requests that must pass CI.

### Architecture

```
MCP client ──stdio──> server.py ──> tools.py (read-only tools, argument checks, caps)
                                      │
                                      ├── cache.py      TTL cache: age, stale flag, stale fallback
                                      │
                                      └── sources/<api>.py ──httpx──> upstream API
                                              │  own rate limiter; retries with backoff
                                              │  raw JSON validated, then normalised
                                              v
                                          models.Reading / models.Dataset
```

| Module | Role |
| --- | --- |
| `tools.py` | The MCP tools. One HTTP client, the sources and the cache are shared through the server lifespan. |
| `sources/data_gov_sg.py` | Singapore real-time APIs and dataset catalogue. |
| `sources/pegelonline.py` | German water levels. |
| `sources/govdata.py` | German dataset catalogue (CKAN). |
| `sources/__init__.py` | `Source` and `Catalogue` protocols, HTTP client, retries. |
| `models.py` | `Reading`, `Dataset` and `Licence`. |
| `cache.py`, `ratelimit.py` | TTL cache, sliding-window limiter and token bucket. |

## Sources and licences

| Source | Licence | Notes |
| --- | --- | --- |
| data.gov.sg real-time APIs and catalogue | [Singapore Open Data Licence v1.0](https://data.gov.sg/open-data-licence) | Attribution required. |
| PEGELONLINE (WSV) | [Datenlizenz Deutschland Zero 2.0](https://www.govdata.de/dl-de/zero-2-0) | **Unchecked raw data, provided without warranty of accuracy.** Gauges may carry a comment such as maintenance work; it is passed on as the reading's `note`. |
| GovData catalogue | Per dataset | Each dataset has its own licence, set by its publisher. The tools return it with every result; check it before reusing the data. |

The tools return the licence and its link with every set of readings and every dataset, so an
assistant can attribute its answer.

## Limits

- **No keyword search for Singapore datasets.** data.gov.sg's public API lists the catalogue page
  by page but has no search; the website's search is not in the API. `search_datasets` says so
  and browses instead.
- **Latest values only.** No history or forecasts yet.
- **Names, not places.** Stations are found by name, not by distance from a location.
- **Raw data.** Values are passed on as published. PEGELONLINE in particular publishes unchecked
  raw data.
- **In-memory cache, per connection.** Over stdio that is one cache per running server; nothing is
  stored on disk.
- **Keyless rate limits.** data.gov.sg allows 6 keyless calls per 10 seconds, so a burst of more
  than 6 Singapore calls waits up to 11 seconds for the rate limiter.

## Development

```sh
uv sync
uv run ruff format . && uv run ruff check .
uv run mypy                    # strict
uv run pytest
```

## How Claude Code was used

This project was built with [Claude Code](https://claude.com/claude-code), Anthropic's coding
agent.

- **I set the scope and the rules.** Each week I wrote the goals, the stack, and the constraints:
  read-only, no API keys, licences shown, no personal data in the repo. I chose the licence and
  approved every merge.
- **Claude Code wrote most of the code and tests,** made the live API calls that showed where the
  documentation and the real responses differ, and recorded the test cassettes.
- **I reviewed the work and corrected it.** I read what was built, and sent back corrections where
  it missed what I wanted.
- **Every change went through review before push.** I made it a rule that each change pass Claude
  Code's code-review and security-review agents before pushing. I read what those agents found
  and how each finding was fixed. In week 2 they found about 30 issues, among them personal data
  in recorded GovData responses, a harvest date mistaken for the data's change date, and readings
  flagged by the gauge operator as unreliable. All were fixed, and tests now guard them.
- **I challenged the decisions.** Where I disagreed with a design choice or a fix, we discussed
  the trade-offs and agreed on the outcome together, instead of accepting the agent's first
  answer.
- **The workflow was ordinary engineering:** one GitHub issue, branch and pull request per item,
  CI required on `master`, and nothing merged without my approval.

The agent was fast, but it was not always right: my reviews, the review agents and the tests
caught its mistakes.

## Roadmap

- [x] Shared reading model, per-source rate limiter, retries, cache with freshness
- [x] Singapore: temperature, rainfall, humidity, wind, PM2.5; dataset catalogue
- [x] Germany: PEGELONLINE water levels; GovData catalogue
- [x] Read-only MCP tools; Claude Desktop setup
- [ ] Find stations near a location
- [ ] Singapore: PSI
- [ ] Netherlands source
- [ ] Publish to PyPI

## License

Code: [MIT](LICENSE). Data: see [Sources and licences](#sources-and-licences).
