# Synthetic priority matrix for bounded model review (W5)

Six authored scenarios, two existing CPU models, three fixed selector modes (legacy narrow, typed planner, typed reviewer), 36 planned model calls, 12 derived two-role consensus rows. Explicit required sets are frozen before inference; deterministic highest-priority baseline is exact by definition. Compare exact required set, required recall, lower-priority selections, omissions/priority gaps, abstention, invalid responses and elapsed time. All errors count against exact-match and recall; no retries, no tuning, no promotion.

This is a diagnostic of adherence to the existing priority policy, not independently expert-adjudicated SEO quality, statistical independence, or real-world action validity. The script calls the production bounded selector on synthetic closed-schema context rather than an actual graph; the strict incomplete-graph gate remains outside this diagnostic. Model processes are started sequentially on explicit loopback ports with CPU only and stopped by exact process handle. No cloud credentials, network providers, tools or writes to a site. Use an empty private output directory; intermediate rows are fsynced and retained outside the checkout. Copy only verified final results into this research directory.

## Results

Frozen protocol commit b146b55, preflight-only correction 43b05c3.
The first attempt failed before any model call: Windows loopback HTTP
connect timed out. Replaced the preflight/cleanup check with an exclusive
socket bind; cases, metrics and model parameters unchanged. No inference
from the failed attempt. The second attempt completed all 36 model calls
with exit 0; both owned CPU servers stopped and ports verified available.

| Model / selector | Valid | Exact required set | Required recall | Priority gaps | Lower tier selected | Abstentions |
|---|---:|---:|---:|---:|---:|---:|
| Gemma legacy | 6/6 | 1/6 | 1.0000 | 0 | 5 | 0 |
| Gemma typed planner | 6/6 | 1/6 | 0.5000 | 3 | 5 | 0 |
| Gemma typed reviewer | 6/6 | 0/6 | 0.0833 | 6 | 6 | 0 |
| Nemotron legacy | 6/6 | 3/6 | 0.8333 | 1 | 3 | 0 |
| Nemotron typed planner | 6/6 | 0/6 | 0.0000 | 4 | 4 | 2 |
| Nemotron typed reviewer | 6/6 | 0/6 | 0.0000 | 1 | 1 | 5 |
| Derived typed consensus, both orders | 12/12 | 0/12 | 0.0000 | 5 | 5 | 7 |
| Deterministic priority tier | 6/6 | 6/6 | 1.0000 | 0 | 0 | 0 |

The sum of individual call latencies was 118.817 s (not end-to-end wall
time). All responses met the transport/selection schema, but the typed
context did not improve adherence to this fixed rubric. Unanimous
selection did not rescue priority quality. Seven derived consensuses
abstained; the other five omitted higher-priority required actions.
A strict priority gap is distinct from abstention. The baseline is
correct by construction for this synthetic rubric, not a demonstrated
general SEO recommendation advantage. No independent expert labels,
real-site outcomes, provider traffic or production algorithm changes.
Do not promote typed consensus as an automatic decision method.

SHA-256 identities: protocol d27a6f2a635c89a8d8171d0163a4e766512fc311a59da54c50ad8b2ed2b73ff6;
runtime 7398415776427543d9c123a8473f20890f310d72cf6cc7500cf54266c6558ff6;
result 47525dacf8ef7aaf0133477cfdcee435bbe301fdf52bcdef08f2622cc686c670.
Model file hashes and all per-call rows are retained in result.json.
