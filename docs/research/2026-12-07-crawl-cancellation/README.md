# Cooperative wait cancellation diagnostic

Source: `222325033716cc711b161296942676b0c28c3815`.
Windows, Python 3.12.10, mock transport and resolver.
Ten repetitions per stage, a 30-second requested wait, stop token
set 75 ms after the synchronization gate. Exactly one request
was issued in each trial; no external HTTP or DNS.

| Stage | Median request-to-return ms | Maximum observed ms |
|---|---:|---:|
| Retry-After | 25.29 | 25.90 |
| Crawl-delay | 25.52 | 26.13 |

The gate offset was fixed before measuring and is favorable relative
to the 50-ms polling period; these observations are not a worst-case
latency bound or percentile guarantee. Measures stop token to fetch
return only, not DNS, socket blocking, analysis, persistence or CLI
process exit. See original [script](reproduce.py.txt) and
[results](result.json). Script and output hashes (LF bytes):

- Script: `250a25cbae99d068d677df0dd60fadf98ca537ab9b37590b06e36f455ca73cdc`
- Result: `8aacd7a4c3e754eabca3de942cf724efd3a19abadacf06f7d57aa0e39827d5f4`

Reproduce using the exact source commit, copy the script to a disposable
directory as reproduce.py and run with the engine environment.
