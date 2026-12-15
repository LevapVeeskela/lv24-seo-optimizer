# W3 order-variation diagnostic (2026-12-15)

Engine source: main `b4b1f93148444de114dcb34f94617945a4a0068a` (engine `0.18.1`).
Synthetic only, offline, no provider access, no production change. Seed `20261215011`.

## Protocol

For each of eight cells (`groups` in {20, 4}, fixed shocks -3, 0, +3, +5), run the
production percentile interval on every possible count `k = j * (20 // groups)`
for 12 input orders: the sorted baseline (negative values first) and 11
deterministic random permutations. Use exact Binomial(groups, 1/2) weights and
the production `_interval` (2,000 deterministic bootstrap draws, seed 20261209).
This is 1,248 interval calls: `12 * 4 * (21 + 5)`.

`result.json` records the deterministically reproduced output (normalized from
the supervisor receipt: machine-specific source path and elapsed time omitted).

## Findings and scope

- All eight fixed-order coverages equal the exact oracle in
  [`../2026-12-14-exact-bound/result.json`](../2026-12-14-exact-bound/result.json).
- Coverage did not change across the 12 input-order replicates in any of the
  eight cells (`different_coverage_orders = 0` for every cell).
- Endpoints can vary with input order even when coverage is unchanged:
  endpoint variants were 30, 31, 29, 28 for groups=20 and 8, 8, 8, 7 for
  groups=4 (counts per cell across the 12 replicates).
- The +5 cells violate the caller bound (+/-3), so the guarded interval is not
  a repair for that violation.
- **Scope limit:** 12 orders per cell on synthetic data are not a general
  permutation enumeration, not a 100% coverage guarantee, not a causal claim,
  not external validation, and not real-site evidence. Only these eight cells
  and input orders were tested.

## Reproduction

From a checkout in the existing offline environment:

```bash
uv run --offline --no-sync python docs/research/2026-12-15-order-variation/reproduce.py.txt
```

Compare the printed JSON numerically with `result.json` (ignore whitespace and
machine-specific fields if the environment differs). The targeted evidence
contract test is `tests/unit/test_w3_order_evidence.py`.
