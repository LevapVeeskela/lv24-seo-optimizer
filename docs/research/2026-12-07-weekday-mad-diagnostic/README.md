# Weekday MAD diagnostic: negative result retained

Date: 2026-12-07. Source: engine commit
`0c9fbb084ee5e9e0cb9ea4767edecc482985817f`, profile
`weekday_mad_experimental_v1`. Seed 20261207, 200 replicates per scenario.
No external data, provider calls, threshold search or model deployment.
The original diagnostic program and JSON result are archived verbatim
with the script SHA-256 inside the result. Result SHA-256:
`6eab2933ff193344c46332cdd7d64eba53fa9d407b56331fc4e1359cd1effc42`.

Reproduce from the source commit with its installed engine: copy
`reproduce.py.txt` to an isolated temporary directory as `reproduce.py`,
then invoke it with the environment's Python. It writes a new sibling
`reproduce.json` exclusively (refuses overwrite). The script is diagnostic,
not an engine command or a mandatory CI test.

## Fixed design

35 days per replicate, first 28 training, last 7 holdout. Fixed weekday
click means 100/110/120/115/130/80/70; impression mean 10 times the click
mean. Independent uniform multiplicative jitter at +/-10% or +/-40%,
rounded to counts. A single labeled holdout click cell per injected
scenario (position rotates across weekdays) is multiplied by 0.4,
0.8 or 1.6. All other click and impression cells are labeled negatives.
The production experimental report evaluates each pair with its existing
fixed thresholds, without training on holdout. 1,200 synthetic series,
16,800 evaluated metric-day cells. No real-site generalization implied.

| Scenario | TP | FN | FP | TN | Recall | False-alert rate |
|---|---:|---:|---:|---:|---:|---:|
| Stable null | 0 | 0 | 0 | 2800 | n/a | 0.00% |
| Volatile null | 0 | 0 | 258 | 2542 | n/a | 9.21% |
| Stable drop 60% | 200 | 0 | 0 | 2600 | 100% | 0.00% |
| Stable drop 20% | 6 | 194 | 0 | 2600 | 3% | 0.00% |
| Stable spike 60% | 200 | 0 | 0 | 2600 | 100% | 0.00% |
| Volatile drop 60% | 84 | 116 | 222 | 2378 | 42% | 8.54% |

Unknown cells: zero in this deliberately complete synthetic fixture.
Precision in the volatile drop 60% scenario is 27.45%. The detector is
not suitable for automatic alerting on volatile traffic. The fixed 30%
relative floor also deliberately misses many moderate changes. Stable
results cannot establish real false-alert rates: these series omit
autocorrelation, changing weekday seasonality, holidays, trends, data lag,
query mixture, sustained interventions and missing observations.

## Disposition

Keep the command experimental and read-only; no automatic alert, task,
scheduler, production model promotion or threshold retuning on this
diagnostic fixture. The existing CTR static model also remains default.
For the next evaluation, freeze a separate protocol and untouched seeds
before comparing longer weekday histories, an EWMA/seasonal baseline and
explicit high-variance abstention. Report coverage/abstention, per-scenario
precision/recall, false-alert rate, runtime and negative outcomes. A fixed
synthetic score is not a production acceptance criterion; labeled real
history and temporal validation remain necessary.
