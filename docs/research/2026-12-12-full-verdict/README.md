# Full production verdict synthetic diagnostic

Exploratory (not preregistered), seed 20261212, 100 trials per scenario,
20 pairs, seven-day windows, MDE 2, pretrend tolerance 0.5.
Independent post noise SD 2, pretrend noise SD 0.3, rounded to integer
window clicks. Shared post shock SD 3 in the dependence scenario.
Calls the actual protocol loader, fingerprint validator and evaluator.
No provider requests, real data or automatic actions.

| Scenario | Above MDE | Below MDE | Inconclusive | Coverage |
|---|---:|---:|---:|---:|
| Null | 0 | 99 | 1 | 91 |
| Boundary | 3 | 2 | 95 | 95 |
| Effect 5 | 100 | 0 | 0 | 96 |
| Null with shared shock | 17 | 66 | 17 | 13 |
| Pretrend 3 | 0 | 0 | 100 | 90 |
| Unknown tracking confounder | 0 | 0 | 100 | 94 |

Coverage counts intervals containing the generating mean, not the
realized shared shock. The boundary is not a strict null below MDE.
The shared shock is intentionally unreported in caller attestations.
The diagnostic demonstrates vulnerability to dependence, not a measured
production error rate. Small Monte Carlo sample and favorable pretrend
noise limit generalization. No causal or real-site validation.
Do not interpret a positive verdict as authorization to act.

Reproduce from repository root: uv run python docs/research/2026-12-12-full-verdict/reproduce.py.txt

The production sensitivity field reports the conditional positive-verdict margin (lower bootstrap endpoint minus MDE), in clicks per page per day. It does not estimate a shock bound or correct coverage. Existing verdicts remain descriptive and unchanged.

Protocol v2 requires a positive, finite shared_shock_bound in clicks per page per day, fixed by the protocol hash. Verdicts use the interval widened by that bound; v1 verdicts are unchanged. This is conditional sensitivity, not an estimated bound or a causal guarantee.
