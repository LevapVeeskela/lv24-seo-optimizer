# Weekly aggregate anomaly evidence

Opt in: `report robust-anomalies --previous ID --current ID --weekly --json`.
Add `--trend` for Theil-Sen residual MAD on eight disjoint weekly totals.
Full seven-day holdout, no imputation. Fixed inherited thresholds: 30%
relative floor, 70 absolute floor, 4 scaled MAD, minimum center 140,
relative scaled MAD cap 0.20. No tuning on holdout. Weekly evidence is
additional to daily observations and does not authorize automated alerts.

Fresh fixed seed 2026121011, 8 scenarios x 300 series. 4,800 metric-week
cells per profile. Daily aggregation is any alert, all seven within
threshold = negative, otherwise abstain. Weekly outcome uses full sums.
Positive means an injected sustained seven-day click drop, never an
isolated daily event. Recall includes abstention; FPR uses all negatives.

| Scenario | Daily V2 | Daily V3 | Weekly V2 | Weekly V3 |
|---|---:|---:|---:|---:|
| Volatile null FPR | 15.17% | 44.17% | 0% | 0.83% |
| Correlated null FPR | 14.67% | 42.5% | 1.33% | 5.33% |
| Correlated drop40 recall | 69.33% | 84% | 45.67% | 51.67% |
| Correlated drop30 recall | 47% | 68.67% | 23.33% | 29.33% |
| Growing sustained drop40 recall | 62% | 100% | 11.67% | 100% |

Weekly aggregation improves coverage and reduces false alerts, but
sacrifices sensitivity to some sustained drops. Trend correction helps
on a growing baseline. Neither profile is calibrated for production
alerts; weekly results cannot establish causality or replace daily
checks. See raw scored and abstained counts; no parameter selection.
Reproduce by copying script as .py and passing a fresh output path.
