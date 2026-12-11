# Unequal-size cluster interval stress test (W3)

Protocol and script frozen in cf5fe27. 3200 simulations, 6400 intervals, 200 replicates per cell. Same random draw per method; target is the pair-weighted mean conditional on fixed sizes. Sizes cycle 2/3/5/10. Compare existing 2000-draw pair percentile bootstrap with a separate weighted cluster sandwich standard error and Student-t critical value.

| Clusters | Scenario | Truth | Pair coverage | Cluster coverage | Pair width | Cluster width |
|---:|---|---:|---:|---:|---:|---:|
| 8 | unequal_gaussian | 0 | 68.5% | 89.5% | 2.941 | 5.769 |
| 8 | unequal_gaussian | 5 | 67.5% | 94.0% | 2.923 | 5.779 |
| 8 | unequal_skew | 0 | 68.0% | 91.5% | 2.917 | 5.646 |
| 8 | unequal_skew | 5 | 69.5% | 90.0% | 2.878 | 5.413 |
| 8 | size_dependent_effect | 0 | 74.5% | 94.5% | 3.146 | 6.568 |
| 8 | size_dependent_effect | 5 | 69.5% | 93.0% | 3.128 | 6.578 |
| 8 | global_shock | 0 | 35.5% | 55.5% | 2.893 | 5.679 |
| 8 | global_shock | 5 | 30.0% | 57.0% | 2.955 | 5.828 |
| 20 | unequal_gaussian | 0 | 72.5% | 92.5% | 1.929 | 3.554 |
| 20 | unequal_gaussian | 5 | 70.0% | 93.0% | 1.899 | 3.446 |
| 20 | unequal_skew | 0 | 70.5% | 92.0% | 1.926 | 3.506 |
| 20 | unequal_skew | 5 | 67.5% | 92.0% | 1.903 | 3.411 |
| 20 | size_dependent_effect | 0 | 76.0% | 96.0% | 2.023 | 3.947 |
| 20 | size_dependent_effect | 5 | 79.0% | 95.0% | 2.022 | 3.962 |
| 20 | global_shock | 0 | 23.5% | 38.5% | 1.933 | 3.651 |
| 20 | global_shock | 5 | 21.5% | 39.0% | 1.917 | 3.501 |

Cluster weighting improves coverage but is not uniformly nominal; a shared global shock violates independence and remains severely undercovered, even at 20 clusters. Size-dependent fixed means may alter sandwich behavior; no claim of exact coverage. Sampling uncertainty is material with 200 replicates per cell (MC SE retained). Endpoint counts are not full verdicts.

This separately specified synthetic simulation is not external expert or real-site validation. No method promotion, no production change, no causal claims. Reproduce with pinned source, protocol and reproduce.py.txt; result SHA-256 f11608b050fcd667a218c2fc93e058f019960dc31ae2e03560d0492d4b5bbeb1.
