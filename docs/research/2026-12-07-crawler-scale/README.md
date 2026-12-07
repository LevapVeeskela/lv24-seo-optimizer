# Offline crawler scalability and sitemap discovery diagnostic

Frozen scripts and original outputs are retained verbatim (LF bytes).
One independent process per size; Windows/Python 3.12.10/SQLite 3.49.1.
No external HTTP or real DNS. These are engineering diagnostics, not acceptance thresholds.

## Full crawl, all rules and SQLite persistence

Source commit `fbe0b6bf0a13efb09c2433457995df88c3371e98`.
Real Fetcher with MockTransport and explicit resolver; binary-tree synthetic HTML;
robots.txt allows all, standard sitemap 404. One run per size, 180-second child deadline.
Elapsed time includes walk, parsing, graph, rules, persistence and envelope construction;
excludes fixture setup, process startup and post-run integrity verification.
Peak RSS is Windows peak working set sampled after the run. DB bytes after Store close.
All expected nodes, edges, request counts, stored rows, issue counts and coverage verified.

| URLs | Seconds | Mock req/s | Peak RSS MiB | DB MiB | Issues |
|---:|---:|---:|---:|---:|---:|
| 100 | 0.117 | 872.0 | 54.5 | 0.52 | 400 |
| 1000 | 0.956 | 1048.3 | 62.7 | 2.16 | 4000 |
| 10000 | 10.431 | 958.8 | 124.9 | 18.84 | 40000 |
| 100000 | 98.476 | 1015.5 | 741.9 | 188.93 | 400000 |

All sizes: 100% synthetic coverage, no errors or blocked URLs, quick_check ok.
100000 URLs are not a guarantee of comparable throughput on any real site.
No real latency, DNS/TLS, retry, pacing, adversarial page size, sitemap or cancellation
latency in this workload. Memory/latency measurements are single runs, not percentiles.

## Paired sitemap discovery

Baseline `fbe0b6bf0a13efb09c2433457995df88c3371e98`; candidate
`006b121dff7f044cfc6ee2af522f3da0b5b5ec88` (PR63, qualification separate).
Two prebuilt disjoint sitemap XML documents plus standard 404, actual parse and
frontier merge; fixed order baseline then candidate. One run per method/size
under concurrent test activity. Equal inventory hashes, queue order and 3 fetch calls.

| URLs | Baseline s | Candidate s | Speedup |
|---:|---:|---:|---:|
| 1000 | 0.0253 | 0.0185 | 1.37x |
| 10000 | 0.7238 | 0.2741 | 2.64x |
| 50000 | 13.7195 | 2.0448 | 6.71x |

The measured gain is workload-specific; no threshold or general throughput guarantee.
Two additional red-first tests establish aggregate sitemap cap and document-budget
defects independently of timing; the candidate also tests nested/duplicate candidates.

## Reproduction and integrity

Copy crawler-scale.py.txt to an isolated directory as crawler-scale.py and run
with the exact baseline engine environment. It creates a new sibling JSON exclusively.
For paired sitemap reproduction, create clean checkouts of both exact source commits
under the script's parent with the names main and wt-sitemap-bounds-20261207.
Run sitemap-merge-scale.py.txt copied to sitemap-merge-scale.py with the shared
locked environment. The script checks exact HEADs and sets source PYTHONPATH per child.
Compare structural invariants, not elapsed times. Neither script touches live data.

- `crawler-scale.py.txt` SHA-256: `7eb20f1021decf9a9230a69a68497f9c5323fec79fa1663fea11ef3ef181f71f`
- `crawler-scale.json` SHA-256: `1dff3e7371ce7652b1d2e4e7382f09e4dc717360ef049fb42d3d75fee3a3e3c4`
- `sitemap-merge-scale.py.txt` SHA-256: `4110612130f8d9ce3eea7104339d0bfbed9dd054732e18480f101ae72efe1e48`
- `sitemap-merge-scale.json` SHA-256: `f557406c4279a91ce3d16cd096953d136f1a7e9575a1d0855167cb43cbf9c6e6`
