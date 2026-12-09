# Controlled real TCP crawler qualification

Candidate source: `121b18fb00c994135f4cff43c7726c7980155a98` (PR 84).
Windows, Python 3.13.12, SQLite 3.50.4; serial loopback HTTP server,
synthetic binary-tree HTML, actual default HTTP transport with explicit
test-only private-address opt-in. No production config changes.
Three repetitions per size, fresh temporary SQLite workspace each time.
Elapsed includes crawling, parsing, rules, graph and persistence,
excludes setup, shutdown and subsequent integrity assertions.

| Pages | Repeats | Median s | Median req/s | Graph edges | Rule observations | Stored unique issues |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 3 | 0.4010 | 254.37 | 99 | 1000 | 600 |
| 1000 | 3 | 3.9525 | 253.51 | 999 | 10000 | 6000 |

All six runs: complete coverage, exact request count (pages + robots
and missing sitemap), graph node/edge counts and unique issue-key
equality, quick_check ok, foreign_key_check empty. The initial diagnostic
found zero graph edges on nondefault ports; a red-first loopback service
test reproduced it and PR 84 preserves the site port in graph construction.
Another initial assertion incorrectly equated raw rule observations with
the deliberately deduplicated SQLite records. The completed diagnostic
asserts exact key-set equality, retaining both counts. Storage keeps
one issue per rule/property/URL with latest detail; it does not preserve
every raw observation as a separate issue record.

See [raw results](result.json) and [script](reproduce.py.txt).
Run the script copied as .py from a separately checked-out exact source
environment, giving a new report output path. Script digest is in result.json.
No external HTTP, DNS, TLS, provider access, or live-site latency; not
a production throughput guarantee. This report is evidence for the
specified candidate head, not a declaration that PR 84 has merged.

Separate real TCP regression tests verify private-address refusal,
redirects, malformed Location, 304, bounded gzip, stalled socket timeout
and cancellation classification. Synchronous socket cancellation still
depends on the read timeout when blocked. Public network/provider smoke
and independent real-site evaluation remain separate gates.
