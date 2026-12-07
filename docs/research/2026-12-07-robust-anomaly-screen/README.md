# Longer weekday history: independent diagnostic

Protocol and implementation frozen in commit
`96b11c3932ea6fc703084adef6bf3c9e588aaa21` before execution.
See [protocol](protocol.md), original [program](reproduce.py.txt) and
[result](result.json). Seed 20261208; 8 scenarios × 300 series.
Both models score the same holdout cells (33,600 per model).
No threshold retuning.

| Scenario | Legacy recall | Candidate recall | Legacy false alerts | Candidate false alerts | Candidate coverage |
|---|---:|---:|---:|---:|---:|
| Stable null | n/a | n/a | 0% | 0% | 100% |
| Volatile null | n/a | n/a | 9.74% | 2.60% | 37.40% |
| Stable drop 60% | 100% | 100% | 0% | 0% | 100% |
| Stable spike 60% | 100% | 100% | 0% | 0% | 100% |
| Volatile drop 60% | 39.33% | 23% | 8.69% | 2.31% | 38.40% |
| Stable drop 20% | 2% | 1.33% | 0% | 0% | 100% |
| Trend null | n/a | n/a | 0% | 0.29% | 99.79% |
| Sustained drop 40% | 96.95% | 95.86% | 0% | 0% | 100% |

False-alert denominators include all labeled negatives; recall includes all
labeled positives. Abstention is neither TN nor FN in the recorded confusion
counts. Volatile drop candidate scored-only recall 57.5% is misleading
without its 23% unconditional recall. Three of five gates pass; recall and
coverage gates fail. **No promotion or automatic alerts.** The longer-history
candidate remains an optional diagnostic. Neither profile is calibrated for
real traffic. No statistical independence or causal claims.

Result SHA-256: `ceaf4041bd3921fb9271013d24110d5afb6768265adf5d03c36829d1ee2dcd44`.

Reproduce by copying the frozen program to a temporary directory, running
with the engine at the frozen commit, and comparing parsed JSON (the program
refuses to overwrite result.json). No provider calls or live data.
