# civic-data-mcp

[![CI](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/ShankarG4697/civic-data-mcp/actions/workflows/ci.yml)

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server that gives AI assistants
access to public civic open data, normalised into one common model with freshness timestamps.

Sources:

- **Singapore**: [data.gov.sg](https://data.gov.sg) real-time weather and air quality
- **Germany**: [PEGELONLINE](https://www.pegelonline.wsv.de) water levels on federal waterways
- **Netherlands**: planned

All sources are public and need no API keys. The server never writes to any upstream system.

> Status: week 1, project skeleton. The only tool today is `list_sources`, a placeholder.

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
npx @modelcontextprotocol/inspector uv run civic-data-mcp
```

Add it to an MCP client such as Claude Desktop:

```json
{
  "mcpServers": {
    "civic-data": {
      "command": "uv",
      "args": ["--directory", "/path/to/civic-data-mcp", "run", "civic-data-mcp"]
    }
  }
}
```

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
                                      ├── cache.py      TTL cache, records fetched_at
                                      ├── ratelimit.py  min interval per upstream API
                                      │
                                      └── sources/<api>.py ──httpx──> upstream API
                                              │  raw JSON
                                              v
                                          normalise.py ──> models.Observation
```

| Module | Role |
| --- | --- |
| `sources/` | One adapter per upstream API. Fetches raw payloads only. Implements the `Source` protocol. |
| `normalise.py` | Maps each source's raw payload to `Observation`. |
| `models.py` | Common model: station, parameter, value, unit, `observed_at`, `fetched_at`. |
| `cache.py` | In-memory TTL cache so repeated tool calls do not hit upstream APIs. |
| `ratelimit.py` | Spaces out calls to each upstream API. |
| `tools.py` | MCP tools, all annotated read-only. |

Adding a country means adding one adapter module and its normaliser. Nothing else changes.

## Roadmap

- [x] Week 1: project skeleton, CI, placeholder tool
- [ ] Singapore: real-time weather (temperature, rainfall, humidity, wind)
- [ ] Singapore: air quality (PSI, PM2.5)
- [ ] Germany: PEGELONLINE stations and current water levels
- [ ] Tools: find stations near a location, latest readings, data freshness
- [ ] Netherlands source
- [ ] Publish to PyPI

## License

[MIT](LICENSE)
