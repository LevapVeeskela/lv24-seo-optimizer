# Paired cluster interval diagnostic (W3)

Protocol and reproduction script frozen in commit 0cd9085 before execution.
Seed 2026121029, 250 replicates per combination of 4 or 10 equal-sized
clusters (5 pairs each), true mean 0 or 5, and three dependence regimes.
The same draw is scored by the existing engine pair-percentile bootstrap
and a candidate Student-t interval of the equal-sized cluster means.
No threshold search, new production method or external data. The 3000
replicates each yield two intervals (6000 total). The nominal target is 95%.

| Clusters | Regime | Truth | Pair coverage | Cluster coverage | Pair width | Cluster width |
|---:|---|---:|---:|---:|---:|---:|
| 4 | Independent | 0 | 91.6% | 94.4% | 3.354 | 5.339 |
| 4 | Independent | 5 | 92.0% | 95.6% | 3.407 | 5.460 |
| 4 | Within-cluster shock | 0 | 71.2% | 94.4% | 3.964 | 9.976 |
| 4 | Within-cluster shock | 5 | 71.6% | 94.4% | 4.026 | 10.559 |
| 4 | Global shock | 0 | 46.0% | 80.8% | 3.993 | 10.363 |
| 4 | Global shock | 5 | 40.8% | 82.8% | 4.061 | 10.384 |
| 10 | Independent | 0 | 94.4% | 96.0% | 2.195 | 2.519 |
| 10 | Independent | 5 | 94.4% | 93.2% | 2.199 | 2.473 |
| 10 | Within-cluster shock | 0 | 76.4% | 95.2% | 2.672 | 4.876 |
| 10 | Within-cluster shock | 5 | 77.6% | 95.2% | 2.658 | 4.841 |
| 10 | Global shock | 0 | 30.0% | 54.8% | 2.657 | 4.802 |
| 10 | Global shock | 5 | 35.2% | 55.6% | 2.651 | 4.822 |

The cluster interval restores approximate nominal coverage under the assumed
independent, equal-size Gaussian clusters. Width increases substantially
and lower-endpoint >= MDE sensitivity under within-cluster gain falls from
180/250 to 51/250 (4 clusters), and from 230/250 to 175/250 (10 clusters).
Under global-shock null, lower-endpoint >= MDE events are 32/250 vs 7/250
(4 clusters) and 36/250 vs 20/250 (10 clusters). The global shock is not
captured by cluster dispersion; increasing cluster count does not solve it.
These are interval endpoint counts, not complete experiment verdicts.
Sampling uncertainty is material with 250 replicates per cell.

Do not promote either method on this diagnostic. A real experiment requires
predefined defensible independent units or time replication, adequate effective
sample size, unequal-size/dependence checks, real-site evidence and independently
specified validation. No causal interpretation, automatic alerts or deployment.
The production descriptive pair bootstrap is unchanged.

Reproduce from the pinned source commit with the Backend test environment:
run reproduce.py.txt as Python with protocol.json and a fresh output path.
The output binds the LF-normalized protocol and module SHA-256 values.
