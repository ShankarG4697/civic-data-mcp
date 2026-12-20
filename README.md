# civic-data-mcp

[![CI](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml)

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server that gives AI assistants
access to public civic open data, normalised into one common model with freshness timestamps.

Sources:

- **Singapore**: [data.gov.sg](https://data.gov.sg) real-time weather and air quality
- **Germany**: [PEGELONLINE](https://www.pegelonline.wsv.de) water levels on federal waterways
- **Netherlands**: planned

All sources are public and need no API keys. The server never writes to any upstream system.

> Status: week 3. Tools: `list_sources`, `list_stations`, `get_latest`, `search_datasets`,
> `describe_dataset`, all read-only.

## Quickstart

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.13 if needed.

```sh
git clone https://github.com/ShankarG4697/civic-data-mcp.git
cd civic-data-mcp
uv sync
uv run civic-data-mcp          # serves MCP over stdio
```

Try it in [MCP Inspector](https://github.com/modelcontextprotocol/inspector) (needs Node.js):

```sh
npx @modelcontextprotocol/inspector uv run civic-data-mcp            # web UI
npx @modelcontextprotocol/inspector --cli uv run civic-data-mcp --method tools/list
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

## Development

```sh
uv run ruff format . && uv run ruff check .
uv run mypy                    # strict
uv run pytest
```

CI runs the same checks on every push and pull request.

## Architecture

```
MCP client ──stdio──> server.py ──> tools.py (read-only tools)
                                      │
                                      ├── cache.py      TTL cache: age, stale flag
                                      │
                                      └── sources/<api>.py ──httpx──> upstream API
                                              │  rate limited by its own ratelimit.TokenBucket
                                              │  raw JSON validated, then normalised
                                              v
                                          models.Reading
```

| Module | Role |
| --- | --- |
| `sources/` | One adapter per upstream API, behind the `Source` protocol. Fetches, validates and normalises to `Reading`. |
| `models.py` | Common model: station, location, measure, unit, value, UTC time, source, licence, plus age and stale checks. |
| `cache.py` | In-memory cache. TTL is each source's update interval; reports age and a stale flag, and serves stale data when upstream fails. |
| `ratelimit.py` | Async token bucket; each adapter owns one, sized to its API's published limit. |
| `sources/govdata.py`, `DataGovSgCatalogue` | Dataset catalogues: search or browse, describe, licence per dataset. |
| `tools.py` | MCP tools, all annotated read-only. |

Tests replay recorded API responses (`tests/cassettes/`), so CI never calls a live API.
Recording strips request headers and response headers except `content-type`, and redacts
personal data (contact names, phone numbers, addresses, e-mails); a test checks every cassette.
Re-record with `uv run pytest --record-mode=rewrite`.

Adding a country means adding one adapter module. Nothing else changes.

## Roadmap

- [x] Week 1: project skeleton, CI, placeholder tool
- [x] Shared reading model and per-source token-bucket rate limiter
- [x] Singapore adapter: temperature, rainfall, humidity, wind speed and direction, PM2.5
- [ ] Singapore: PSI
- [x] Germany adapter: PEGELONLINE current water levels
- [x] Retries with backoff (429, 5xx, timeouts), honouring Retry-After
- [x] Cache with freshness reporting (age, stale flag, stale fallback)
- [x] Catalogue: GovData search and describe; data.gov.sg browse and describe; licence per dataset
- [ ] data.gov.sg catalogue keyword search (no public API for it)
- [ ] Tools: find stations near a location, latest readings, data freshness
- [ ] Netherlands source
- [ ] Publish to PyPI

## License

[MIT](LICENSE)
