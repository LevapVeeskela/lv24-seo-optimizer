# Conditional shared-shock bound: exploratory v2 full-verdict diagnostic

Engine source: 1b4f08ada963974c773e726d1c01f42120a092bb. Fixed seed
2026121407; 40 trials per cell, 20 synthetic pairs, seven-day windows,
MDE 2, caller-specified bound 3 clicks/page/day. Pretrend is exactly zero;
pair-specific post noise SD 2; rounded integer window clicks. The bounded
shock is uniform on [-3,3]; the violation is a fixed +5 shock. The clustered
cell adds four independent Gaussian cluster shocks (SD 3) across groups of
five pairs. It violates pair independence even when the global shock is bounded.
All confounder attestations are clear by construction, not independently verified.

| Scenario | Nominal coverage | Conditional coverage | Nominal lower >= MDE | Guarded above MDE | Guarded below MDE | Inconclusive |
|---|---:|---:|---:|---:|---:|---:|
| Bounded null | 15/40 | 40/40 | 2 | 0 | 10 | 30 |
| Bounded gain (5) | 14/40 | 40/40 | 31 | 10 | 0 | 30 |
| Violated bound null (+5) | 0/40 | 0/40 | 40 | 3 | 0 | 37 |
| Bounded global shock, clustered null | 17/40 | 38/40 | 2 | 0 | 8 | 32 |

Coverage is measured against the generating mean excluding the realized
shock, not against a real site's causal effect. The actual protocol loader,
collection fingerprint validator and evaluator run for every trial. All 160
trials check interval widening, verdict prerequisites and false flags for
estimated bound, verified independence and automatic actions. No threshold
tuning or production change. The observed 40/40 is not a 100% coverage
guarantee; 40 repetitions have substantial Monte Carlo uncertainty. The
violated-bound case gives false above-MDE verdicts even though the true
generating effect is zero. Width reduces sensitivity to gains; cluster
dependence remains an unverified assumption.

This is a small exploratory simulation, not preregistered, external expert
validation, real-site evidence or a causal guarantee. It complements the
earlier v1 full-verdict and cluster stress tests rather than replacing them.
No provider access or writes. Reproduce from the checkout with the existing
offline environment: uv run --offline --no-sync python
docs/research/2026-12-14-conditional-bound/reproduce.py.txt (one line).
Compare stdout JSON with result.json. No new dependency.
