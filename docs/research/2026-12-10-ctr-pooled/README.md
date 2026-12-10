# Pooled-history CTR screen

Fixed seed 2026121019, 200 replicates in four scenarios, eight windows
and three position bands, 600 independent Bernoulli impressions per
band/window. Compare one, two and four training windows on the same
last four holdouts per series. 3200 folds per profile, 5,760,000 scored
impressions per profile; shared holdouts are not independent samples.
No tuning or selection based on these results.

| Scenario | One-window Brier | Two-window | Four-window | Four-window relative gain |
|---|---:|---:|---:|---:|
| Stable | .183202 | .182787 | .182618 | +.319% |
| Alternating | .164197 | .155760 | .155714 | +5.166% |
| Step change | .123542 | .124889 | .127588 | -3.275% |
| Gradual decline | .135859 | .136157 | .137381 | -1.120% |

Pooling stabilizes stationary/alternating rates but lags a persistent
shift. Stable improvements are below the existing provisional 1%
screen threshold. Do not select or promote a model from these synthetic
results. Real-site temporal dependence, selection bias and changing
query/page mixes are not represented. Reproduction script and exact
candidate module digest retained. Initial diagnostic used an
unserialized dataset identity and failed validation; corrected identity
uses byPage and canonical JSON, fresh output file.

`report ctr-evaluation --history-windows 2` (or 3/4) is opt-in. Baseline
and pooled model are scored only on impressions supported by the
immediately previous window. Extra support is explicitly counted but
excluded from paired scoring. Every training window precedes holdout;
capped older windows invalidate a fold. At least four holdouts required.
