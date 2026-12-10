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

## Multi-window CTR screening

```bash
lv24-seo report ctr-evaluation --collection SHA1 --collection SHA2 --collection SHA3 --collection SHA4 --collection SHA5 --strict --json
```

Supply 5..13 distinct same-dataset collection IDs oldest first, with equal,
adjacent nonoverlapping date windows and identical row caps. All are read in
one read-only transaction (32 MiB per collection, 64 MiB total serialized
input). Each fold trains only on the immediately preceding window and scores
the next window once. The existing fixed curve, prior and supported bins
are unchanged. Every fold is returned, including failures and insufficient
data. This is chronological evaluation, not independent statistical samples.

The provisional engineering screen requires all 4..12 folds to be eligible:
no capped collection, at least 1000 scored holdout impressions, at least
three scored position bins and at least 80% of observed holdout impressions
scored. The adaptive model must have strictly lower Brier loss in at least
75% of folds and a relative improvement of at least 1% in impression-weighted
pooled loss. Ineligible folds result in a null screen and strict exit 5.
An eligible negative result is still a valid report (exit 0). Pooled scores
for eligible folds are descriptive and cannot override an ineligible fold.
These fixed thresholds are not a statistical significance test or calibrated
acceptance guarantee. Promotion is always false, even on a passed screen.
There is no automatic training, saved model or change to weekly reporting.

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
The [fixed synthetic diagnostic](../research/2026-12-07-weekday-mad-diagnostic/README.md)
found 9.21% false alerts on volatile null series and 42% recall for volatile 60% drops.
The negative result rules out automatic alerting under this uncalibrated profile.

All reports remain provider-limited even below the requested cap. Strict
exit 5 flags insufficient, missing, capped or omitted evidence. Exit 0 means
the narrow report completed, not an absence of SEO problems or proof of
causal effect. Invalid inputs return the standard error envelope.

## Longer-history diagnostic (experimental)

`report robust-anomalies --previous TRAIN_SHA --current HOLDOUT_SHA --strict --json`
requires 56 training days followed by seven holdout days. It abstains for
relative scaled MAD >0.20; abstention is incomplete (strict exit 5), not
clean evidence. The [independent synthetic screen](../research/2026-12-07-robust-anomaly-screen/README.md)
failed recall and coverage gates. No automatic alerts or default change.

### Pooled training history (experimental)

Add `--history-windows 2` (2–4 supported) to `report ctr-evaluation`,
and supply at least history + 4 adjacent collections, oldest first.
Pooled counts use the same fixed monotone curve and one set of priors.
The single-window and pooled curves score the same supported holdout
impressions; additional pooled-only support is reported separately.
The screen compares pooled Brier to the single-window adaptive baseline.
No automatic window selection, no promotion, no calibrated significance.
See [paired synthetic diagnostic](../research/2026-12-10-ctr-pooled/README.md).

### Experimental training-only adaptive anomaly profile

```bash
lv24-seo report robust-anomalies --previous TRAIN_SHA --current HOLDOUT_SHA --adaptive --weekly --strict --json
```

For each weekday/metric and (optionally) full-week metric, compare median
and Theil-Sen one-step forecasts at three rolling origins inside the eight
training weeks (prefix lengths 5, 6, 7). Choose trend only if all three
trend forecasts are positive, median error is nonzero, trend MAE improves
by at least 20%, and trend wins at least two folds. Otherwise choose median.
Then fit the chosen model on all eight training weeks. Expose fold MAEs,
wins, selected profile and expected value. No holdout value selects the
profile, no fallback after observing the holdout, and no relaxation of the
existing volume/volatility/missing-data abstention gates. A selected trend
with nonpositive final forecast abstains. --trend and --adaptive are
mutually exclusive; old default and explicit trend contracts unchanged.
Three training folds are not a calibrated model-selection study; there is
no independent real-site validation, automatic alert or model promotion.
