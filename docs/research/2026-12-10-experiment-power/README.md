# Paired normal power planning diagnostic

Fixed seed 2026121023, 20,000 simulated normal sample means per
scenario, known assumed variance, practical MDE=2. This only checks
the implementation of the stated normal approximation.

| Pairs | Assumed effect | SD | Design effect | Nominal | Simulated |
|---:|---:|---:|---:|---:|---:|
| 20 | 5 | 5 | 1 | 76.53% | 76.37% |
| 25 | 5 | 5 | 1 | 85.08% | 84.68% |
| 97 | 5 | 5 | 4 | 84.01% | 83.95% |
| 20 | 2 | 5 | 1 | 2.50% | 2.58% |
| 200 | 3 | 10 | 1 | 29.26% | 29.22% |

With effect 5, SD 5, design effect 1, 25 pairs satisfy both the
nominal power and interval-width requirements. Design effect 4
requires 97. Effect 3, SD 10 requires 785, outside the 200-pair
protocol cap. No actual bootstrap, GSC, causal or site-level power
validation. Dependence inflation is an assumption, not an estimate.
