# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2027-01-02

First release: a read-only MCP server over Singapore and German public open data.

### Added

- MCP tools, all annotated read-only, with schema-checked arguments and capped responses:
  `list_sources`, `list_stations`, `get_latest`, `search_datasets`, `describe_dataset`.
- Singapore (data.gov.sg): air temperature, 5-minute rainfall, relative humidity, wind speed,
  wind direction and PM2.5 by region; dataset catalogue browse and describe.
- Germany: PEGELONLINE current water levels in cm against gauge zero, with gauge comments as
  notes; GovData catalogue keyword search and describe, with each dataset's licences.
- One `Reading` model for all sources, with UTC observation time, source, licence, age and a
  stale flag.
- A rate limiter per source. data.gov.sg real-time calls go through a sliding window of 6 calls
  per 11 seconds, below its keyless limit, so up to 6 go at once. The catalogues and PEGELONLINE
  use a gentler token bucket.
- Retries with exponential backoff and jitter on timeouts, network errors, 429 and 5xx,
  honouring `Retry-After`, within a 45-second deadline.
- An in-memory cache with a TTL per measure, reporting each answer's age; it serves the last
  good answer, marked stale, when upstream fails.
- `get_latest` states source, licence and licence link once per response, not on every reading
  (20 stations: 7.6 KB down to 5.1 KB).
- The PEGELONLINE gauge list loads in the background at start-up, so the first water-level
  question is answered from cache; `CIVIC_DATA_MCP_WARM_UP=0` turns it off.
- A live eval script, `evals/run_evals.py`, with results in `evals/EVALS.md`.
- Tests that replay recorded API responses, with request headers stripped and personal data
  redacted, and a test that checks every recording; a test over stdio.
- CI: ruff, mypy strict and pytest on every push and pull request.

### Known limits

- No keyword search of the data.gov.sg catalogue: its public API has none.
- Latest values only; no history, forecasts or search by location.
- PEGELONLINE gauges that report against sea level (m+NN) are skipped.

[Unreleased]: https://github.com/ShankarG4697/civic-data-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ShankarG4697/civic-data-mcp/releases/tag/v0.1.0
