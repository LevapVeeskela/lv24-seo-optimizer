# Paired weekday MAD diagnostic: negative sensitivity trade-off

Fixed seed 2026121003; 200 series in each of eight scenarios, 63 days each.
Compare existing 28-day and 56-day training profiles on the exact same
7-day holdout. 22,400 metric-day cells per profile. No threshold tuning.
Uniform innovations, AR(1) noise, linear trend and injected click effects;
see reproduce.py.txt for complete protocol. Counts include abstained
positive and negative cells separately. Recall uses all labelled positives
(including abstentions); both all-cell and scored-only false-alert rates
and coverage are reported, avoiding selective evaluation.

| Scenario | V1 all-cell FPR | V2 all-cell FPR | V1 recall | V2 recall | V2 coverage |
|---|---:|---:|---:|---:|---:|
| Stable null | 0% | 0% | n/a | n/a | 100% |
| Volatile null | 9.68% | 2.25% | n/a | n/a | 37.79% |
| Stable drop 60% | 0% | 0% | 100% | 100% | 100% |
| Stable drop 20% | 0% | 0% | 2% | 1% | 100% |
| Volatile drop 60% | 8.96% | 1.96% | 43.5% | 22% | 39.68% |
| Correlated null | 8.21% | 2.46% | n/a | n/a | 47.96% |
| Trend null | 0.04% | 1.04% | n/a | n/a | 99.64% |
| Correlated sustained drop 40% | 5% | 1.79% | 35.07% | 19.5% | 74.29% |

V2 reduces false alerts but sacrifices sensitivity and coverage; conditional
FPR on scored volatile-null observations is 5.95%. Neither qualifies for
automatic alerts. The trend and sustained-effect cases motivate a separate
pre-registered trend-aware or sequential detector and an untouched test
corpus; no parameter selection on these results. No real-site calibration.

Reproduce: copy reproduce.py.txt to a temporary .py file, invoke from an
isolated environment at the source commit in result.json, and pass a fresh
output file path. This diagnostic is not mandatory CI.
