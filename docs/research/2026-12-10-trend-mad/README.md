# Experimental trend-aware weekday anomaly profile

Opt in with `report robust-anomalies --previous ID --current ID --trend --json`.
Eight chronological observations per weekday, Theil-Sen slope, median
intercept, one-week extrapolation and residual MAD. Existing threshold
constants and abstention policy unchanged. Nonpositive forecast abstains;
low historical or predicted volume remains unscored. No holdout fitting.
Default v2 profile unchanged; no automatic alerts.

New fixed seed 2026121007, 11 scenarios x 200 series, 30,800 holdout
metric-day cells per profile. Complete protocol and counts in script/report.
No threshold search. Module digest recorded. Run copied script with new
output file path in candidate environment.

| Scenario | V1 | V2 | V3 |
|---|---:|---:|---:|
| Growing trend null: all-cell FPR | .071% | 1.429% | 0% |
| Growing trend drop40: all-positive recall | 70% | 14.5% | 98.5% |
| Volatile null: all-cell FPR | 8.5% | 1.75% | 7.61% |
| Correlated sustained drop40: recall | 37.5% | 21.71% | 32.14% |
| Correlated sustained drop40: FPR | 4% | 1.79% | 5.71% |

V3 corrects simple linear trend bias but is materially worse on noisy
nulls than V2; conditional FPR on scored volatile-null cells is 14.2%.
No profile is qualified for automated alerts. Real labelled traffic,
prediction uncertainty, multi-day aggregate/sequential evidence and
independent validation are still required. No model promotion.
