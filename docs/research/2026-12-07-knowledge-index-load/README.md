# Bounded knowledge index load diagnostic

Source: `a76df03ea0345ea8557ca1354011e04608238659`.
Original fixed script [reproduce.py.txt](reproduce.py.txt), measured
[result.json](result.json). Script SHA-256 verified against recorded
result. Result SHA-256 (LF bytes): `fb59fb2d56382ab3023c55da7a098cf58bebb45c680135bb3290b245ab9fdad9`.

Windows, Python 3.12.10, SQLite 3.49.1, one synthetic canonical hub at
each size, two complete observed runs, two rule identities per page,
one local issue and five local tasks per identity. No receipts.
All files disposable, no provider calls. Five repeated searches for
noindex with limit 20, followed by one source-verified search.
Timing includes tracemalloc and concurrent test activity.

| Pages | Nodes | Edges | Index bytes | Create ms | Median search ms | Verify search ms | Python peak bytes |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 17 | 20 | 40960 | 60.89 | 3.14 | 7.70 | 151687 |
| 10 | 152 | 200 | 151552 | 53.86 | 18.62 | 39.74 | 944603 |
| 30 | 452 | 600 | 417792 | 227.28 | 59.62 | 146.28 | 2601937 |

Repeated results equal in all cases. Source and index bytes unchanged
during reads. At 30 pages, 30 matching nodes and 20 returned: truncation
explicit. Python allocations are not total RSS. One fixture per size,
not a stable latency percentile or a throughput claim. This is not a
crawler benchmark, real-site test or platform performance gate.

Reproduce from the exact source commit by copying the script to a
disposable directory and executing with the engine environment. It
creates disposable SQLite workspaces and exclusively creates the
sibling JSON output. Compare structural invariants, not timings.
No threshold was fitted to these observations.
