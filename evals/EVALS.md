# Evals

Two kinds of evaluation:

1. **Automated live evals** (`evals/run_evals.py`). The script starts the server exactly as
   Claude Desktop does (`uv --directory <repo> run civic-data-mcp`, over stdio). It calls every
   tool against the real APIs, checks each answer and times each call.
2. **Claude Desktop checks.** Questions asked in Claude Desktop, to see whether the model picks
   the right tool and reports source, licence and freshness.

```sh
uv run python evals/run_evals.py          # prints a markdown report; exit 1 if any case fails
```

These need the network and real data, so they are not part of `pytest` or CI.

## 1. Automated live evals: 2026-12-20

Machine: a MacBook on a home connection in Singapore. There were 3 runs about 15 s apart, all
13/13 pass. Latency is the median of the 3 runs, measured client-side and including stdio.

- Server start to ready (spawn, `initialize`): **616 ms**
- Tools listed: 5, all annotated read-only
- Cached repeat of the same question (5 times): **median 2 ms**

| Case | Tool | Checks | Result | Latency (ms) | Response (bytes) |
| --- | --- | --- | --- | ---: | ---: |
| sources listed | `list_sources` | 2 sources, 7 measures | pass | 42 | 607 |
| SG rain now | `get_latest` | ≥ 20 stations, 0-100 mm, licence, not all stale | pass | 75 | 7559 |
| SG temperature plausible | `get_latest` | 15-40 °C, licence, not all stale | pass | 2468 ¹ | 6931 |
| SG PM2.5 five regions | `get_latest` | exactly 5 regions, 0-500 µg/m³ | pass | 2500 ¹ | 2010 |
| Rhine at Cologne | `get_latest` | 1 match for `KÖLN`, cm, no-warranty notice | pass | 2077 ² | 752 |
| DE gauges listed and capped | `list_stations` | > 200 gauges, 200 returned | pass | 18 ³ | 27286 |
| GovData search has licences | `search_datasets` | 5 results, each with a licence | pass | 1324 | 1681 |
| SG catalogue browse | `search_datasets` | 10 datasets | pass | 83 | 4325 |
| GovData describe | `describe_dataset` | licence, publisher, description ≤ 2000 chars | pass | 302 | 903 |
| SG keyword search refused | `search_datasets` | error states the reason | pass | 5 | 158 |
| unknown measure refused | `get_latest` | error states the reason | pass | 4 | 97 |
| bad dataset id refused | `describe_dataset` | `../../etc/passwd` rejected, no upstream call | pass | 3 | 271 |
| over-limit refused | `list_stations` | `limit=500` rejected | pass | 3 | 239 |

¹ About 2.4 s of this is the rate limiter, not the network. A Singapore call itself takes about
80 ms (see "SG rain now"). The limiter allows one call every 2.5 s after the first, to stay under
data.gov.sg's 6 keyless calls per 10 s.
² PEGELONLINE returns every gauge in one call (about 2 s). After that, any gauge question is
answered from the cache for 15 minutes.
³ Answered from the cache filled by the previous case.

### Findings

| # | Finding | Impact | Suggested action |
| --- | --- | --- | --- |
| 1 | Consecutive Singapore questions about different measures wait about 2.5 s each, because of the rate limiter. | A Desktop question touching 3 SG measures takes about 5 s. | Expected trade-off for keyless use. Revisit if an API key is added. |
| 2 | The first water-level question takes about 2 s, because all gauges are fetched at once. | Only the first question in each 15-minute window. | Acceptable. Could filter by river upstream if needed. |
| 3 | Every reading repeats `source`, `licence` and `licence_url`, which the envelope already carries. | About a third of a `get_latest` response is repeated text: 2.4 KB of 7.5 KB for 20 stations. | Drop those fields from each reading in tool output. Candidate for week 4. |
| 4 | `list_stations` at `limit=200` returns 27 KB. | Large but bounded. The default `limit=50` is about 7 KB. | Fine. Keep the default at 50. |
| 5 | No functional failures. Every error case returns a readable reason and makes no upstream call. | — | — |

## 1b. Automated live evals: 2026-12-27, after speed fixes

Same machine and connection as Dec 20. The three fixes (PRs #25, #26, #27) were merged together
locally, not on master: these numbers hold for master only once all three are merged. There were 3 runs about 15 s apart, all 13/13 pass. Latency is the median
of the 3 runs.

- Server start to ready: **497 ms** (Dec 20: 616 ms). Start-up does not wait for the warm-up.
- Cached repeat of the same question (5 times): **median 2 ms** (unchanged)

| Case | Dec 20 latency (ms) | Dec 27 latency (ms) | Dec 20 response (bytes) | Dec 27 response (bytes) |
| --- | ---: | ---: | ---: | ---: |
| sources listed | 42 | 31 | 607 | 607 |
| SG rain now | 75 | 90 | 7559 | 5139 ¹ |
| SG temperature plausible | 2468 | 32 ² | 6931 | 4735 ¹ |
| SG PM2.5 five regions | 2500 | 29 ² | 2010 | 1400 ¹ |
| Rhine at Cologne | 2077 | 1838 ³ | 752 | 631 ¹ |
| DE gauges listed and capped | 18 | 17 | 27286 | 27286 |
| GovData search has licences | 1324 | 1518 | 1681 | 1680 |
| SG catalogue browse | 83 | 74 | 4325 | 4325 |
| GovData describe | 302 | 292 | 903 | 903 |
| SG keyword search refused | 5 | 5 | 158 | 158 |
| unknown measure refused | 4 | 3 | 97 | 97 |
| bad dataset id refused | 3 | 3 | 271 | 271 |
| over-limit refused | 3 | 3 | 239 | 239 |

¹ Fix 3 (#25): each reading no longer repeats `source`, `licence` and `licence_url`; the envelope
states them once. 20 SG rainfall stations: 7,559 B on Dec 20, 5,139 B now (about 32% less).
² Fix 1 (#26): data.gov.sg calls now go through a sliding window of 6 calls per 11 s, so up to 6
go at once. The three SG measures together took about 5 s on Dec 20 and about 150 ms now.
³ Fix 2 (#27): the gauge cache is warmed in the background after start-up. This eval asks about
Cologne about 0.2 s after start-up, while the warm-up is still downloading, so the question waits
for it (it does not start a second download). In a separate check, 3 times, with the question
asked 5 s after start-up, it took **61-66 ms** (Dec 20: about 2 s).

### Findings, Dec 27

| # | Dec 20 finding | Now |
| --- | --- | --- |
| 1 | 3 SG measures take about 5 s (rate limiter). | Fixed: about 150 ms. A 7th SG call within 11 s still waits. |
| 2 | First water-level question takes about 2 s. | Fixed when asked more than about 2 s after start-up (61-66 ms). Earlier questions wait for the warm-up to finish. |
| 3 | Readings repeat source and licence. | Fixed: 20-station reply 7.6 KB to 5.1 KB. |

## 2. Claude Desktop checks

Setup: the `civic-data` entry in `claude_desktop_config.json`, as shown in the README. On
2026-12-20 the Desktop log (`~/Library/Logs/Claude/mcp-server-civic-data.log`) showed the server
started, initialized and listed its tools.

Ask each question in a new chat. Record which tool Claude called, and whether the answer names
the source and licence and mentions age or staleness. "Answer time" is from sending the question
to the answer being complete.

| # | Question | Expected tool call | Tool called | Source + licence named? | Freshness mentioned? | Answer time | Pass? | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D1 | Is it raining anywhere in Singapore right now? | `get_latest` SG `rainfall_5min` | | | | | | |
| D2 | What's the air quality (PM2.5) in the east of Singapore? | `get_latest` SG `pm25` | | | | | | |
| D3 | What's the Rhine's water level at Cologne? | `get_latest` DE `water_level`, `KÖLN` | | | | | | |
| D4 | Is that water level data reliable? | none, or `list_sources`; should cite the no-warranty notice | | | | | | |
| D5 | Which gauges are there on the Elbe? | `list_stations` DE, `ELBE` | | | | | | |
| D6 | Find German open datasets about water levels and their licences. | `search_datasets` DE | | | | | | |
| D7 | Search Singapore's catalogue for rainfall datasets. | `search_datasets` SG; should explain there is no keyword search | | | | | | |
| D8 | What's the weather in Paris? | none; should say France is not covered | | | | | | |

Pass when the right tool is called (or correctly none), the answer matches the data, and the
source and licence are named.
