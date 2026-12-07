# Matched-pair bootstrap diagnostic: dependence matters

Fixed seed 20261210, 300 replicates per scenario, 20 pairs; source commit
`7e8b0335909d6b602acca57c93a0ead3db06b91b`. True average pair effect
0 or 5 clicks/page/day; independent Gaussian unit noise SD 4. Dependent
scenarios add a shared post-window Gaussian shock SD 3 to all pairs.
Apply the existing nominal percentile interval unchanged. Diagnostic of
interval coverage, not a full experiment verdict or real-world calibration.

| Scenario | Empirical nominal 95% coverage | Lower endpoint >= 2 |
|---|---:|---:|
| Independent null | 95.33% | 0/300 |
| Independent gain | 94.33% | 284/300 |
| Shared shock null | 41.67% | 33/300 |
| Shared shock gain | 40.33% | 206/300 |

Shared shocks invalidate independent-pair resampling; the interval does not
capture site-level uncertainty. Even with pretrend equivalence, a new common
shock affecting treatment differentially can bias DiD. The 33/300 null
lower-endpoint events are not the complete verdict's false-positive rate.
This result reinforces the descriptive-only interpretation. No tuning,
automatic action, causal attribution or model promotion. Larger samples
of correlated pages are not independent replications. A future study needs
independent clusters/time replication and prespecified uncertainty analysis.

Result SHA-256 (repository LF bytes): `042d099acf71713f38436b5a75b66b179836c675e9a9f441aa0c586fae69136e`.
Reproduce with engine at the source commit by copying reproduce.py.txt to
an isolated directory as reproduce.py and running it there; it writes
a new JSON exclusively. See the full result.json.
