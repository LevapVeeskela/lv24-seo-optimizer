# Exact discrete conditional-bound diagnostic (2026-12-14)

Source engine d07278b08e2510ef5c7257e6b2312837cdaad7f0. Synthetic null mean;
20 pairs with noise independently taking -4 or +4 with probability 1/2,
or four independent clusters of five identical pair noises. Fixed additive
shocks -3, 0, +3 and +5; caller bound 3. The +5 cell violates the bound.
No site data, provider access, causal claim or threshold tuning.

The oracle computes percentile-bootstrap endpoints from the exact
Binomial(20, k/20) CDF, then integrates coverage using Binomial(g, 1/2)
weights, where g is the independent group count. All probabilities are
rational before reporting. For comparison the real engine's 2,000-draw
interval runs on each possible count with negative values ordered first.
Its weighted coverage is conditional on that fixed input order, not
an exhaustive evaluation of all permutations or the full verdict path.
The reported guarded intervals apply the documented +/-3 expansion.
The exact oracle is independent of the engine's resampling implementation.

| Independent groups | Shock | Nominal | Guarded |
|---:|---:|---:|---:|
| 20 | -3 / +3 | 5.77% | 97.93% |
| 20 | 0 | 95.86% | 99.9998% |
| 20 | +5 | 0% | 41.19% |
| 4 | -3 / +3 | 25% | 68.75% |
| 4 | 0 | 37.50% | 87.50% |
| 4 | +5 | 0% | 31.25% |

The ideal and fixed-order production coverage agree in all eight cells;
individual endpoints can differ by one lattice step (0.4). Even a valid
common-shock bound cannot repair invalid independent-pair inference.
No general coverage guarantee, external review or real-site validation
is implied. This complements the full-verdict Monte Carlo evidence.

Reproduce offline with the existing environment:
`uv run --offline --no-sync python scripts/research_conditional_bound_exact.py`.
The JSON is the observed stdout; compare numerically, not by line endings.