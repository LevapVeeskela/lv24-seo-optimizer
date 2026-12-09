# Bounded stateless crawler worker qualification

Source c13b89d85dceef87e298b451bb104113291c65b1. Actual Windows loopback
TCP HTTP, threaded server, synthetic 100-page binary tree with 20 ms
per-page service delay. Three fresh temporary SQLite workspaces per
worker setting. No external traffic, DNS, TLS or real-site claims.
Measured full crawl, HTML parsing, rules, graph and persistence.

| Workers | Peak simultaneous server handlers | Median seconds | Median req/s |
|---:|---:|---:|---:|
| 1 | 1 | 2.5873 | 39.42 |
| 2 | 2 | 1.4969 | 68.14 |
| 4 | 4 | .8752 | 116.54 |
| 8 | 8 | .5866 | 173.88 |

Every run: 102 requests (100 pages + robots + sitemap), 100 nodes,
99 edges, 1000 raw rule observations, 600 stored unique issue keys,
exact key-set equality, quick_check ok and foreign_key_check empty.
No truncation or errors. 8 workers yielded 4.41x speedup in this fixture.
Script and raw report retained with digest. Copy script as .py and run
with a new report output path in a checkout of the exact source.

341 targeted regression tests passed including worker tests, existing
crawler safety, policy/evidence/resolution and trend diagnostics.
Default remains serial. Parallel mode is stateless, bounded batches;
no retries after first 429, no new attempt admissions after stop, already
admitted requests can finish. Socket cancellation remains cooperative.
Positive Crawl-delay disables parallel mode. No provider writes.
