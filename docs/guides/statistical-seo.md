# Experimental statistical SEO (development)

These reports read immutable stored GSC collections using a query-only SQLite
transaction. No provider request, schema migration, model deployment or task
mutation occurs. The default weekly CTR curve remains unchanged.

## Query/page statistics

Collect equal adjacent windows using the same selectors, row cap and observed
byPage aggregation:

```bash
lv24-seo gsc query --start 2026-11-01 --end 2026-11-07 --dimensions query,page --data-state final --aggregation byPage --limit 5000 --json
lv24-seo gsc query --start 2026-11-08 --end 2026-11-14 --dimensions query,page --data-state final --aggregation byPage --limit 5000 --json
lv24-seo report collections --profile query-page --json
lv24-seo report query-statistics --previous TRAIN_SHA --current HOLDOUT_SHA --strict --json
```

Choose collection IDs with the same dataset ID, row cap and adjacent equal
windows. The reader validates hashes, exact dimension keys, observed
aggregation, counts, position, duplicate keys and coverage. Average position
is not an actual rank. Missing keys remain unknown. No query-total rollups.

The training curve uses eight average-position buckets (1, 2, 3, 4, 5, 6-10,
11-20, >20), 200 pseudo-impressions per bucket at the existing static CTR,
then weighted pool-adjacent-violators to enforce non-increasing fitted means.
Only bins with at least 500 actual training impressions are supported.
Unsupported bins expose the existing static reference and do not enter
comparative scoring. The fallback reference is not asserted to be monotone
when mixed with fitted values. The same later rows are scored for static and
adaptive estimates using impression-weighted binary Brier loss calculated
from aggregate successes and failures. At least 3 supported training bins and
1000 scored later impressions are needed for a directional comparison.
This is one experimental split, not walk-forward calibration or a promotion
gate; promotion_authorized is always false, including when adaptive wins.
No model parameters are selected using later rows.

CTR gap candidates require at least 100 observed later impressions and a
fitted reference above the observed CTR's nominal 95% Wilson upper bound.
These descriptive intervals assume independent impressions and do not include
model uncertainty or multiple-testing correction; clicks are scenario gaps,
not predicted uplift. Do not add them to other opportunity scores.

Observed page competition requires at least two positive-impression pages
for the exact query, 100 observed page impressions and runner-up share >=20%.
The denominator is the sum of observed page impressions, NOT query impressions.
A leader switch is reported only with the same observed page-key set and
unique positive leaders in both windows. Multi-page visibility is not proof
of cannibalization or a recommendation to consolidate. Top 10 pages per
query, bounded result count, explicit omissions. Review query/URL data before
sharing.

## Daily anomalies

```bash
lv24-seo gsc query --start 2026-11-01 --end 2026-11-28 --dimensions date --data-state final --aggregation byProperty --limit 100 --json
lv24-seo gsc query --start 2026-11-29 --end 2026-12-05 --dimensions date --data-state final --aggregation byProperty --limit 100 --json
lv24-seo report collections --profile daily --json
lv24-seo report daily-anomalies --previous TRAIN_SHA --current HOLDOUT_SHA --strict --json
```

Exactly 28 adjacent training days and 7 holdout days, same request identity
and observed byProperty aggregation. For each later day, clicks and impressions
are compared separately to the four matching weekdays in training. The alert
threshold is max(10, 30% of median, 4 * 1.4826 * MAD); median below 20 is low
volume. Missing baseline day, missing holdout day or a capped collection is
unknown, never zero. No online updating from the holdout. This is a fixed
heuristic, not a statistically calibrated detector; real false-alert rates,
power, seasonality drift and repeated walk-forward testing remain open.

All reports remain provider-limited even below the requested cap. Strict
exit 5 flags insufficient, missing, capped or omitted evidence. Exit 0 means
the narrow report completed, not an absence of SEO problems or proof of
causal effect. Invalid inputs return the standard error envelope.
