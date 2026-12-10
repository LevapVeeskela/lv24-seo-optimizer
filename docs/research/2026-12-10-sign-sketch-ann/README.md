# Experimental transient sign-sketch ANN diagnostic

1024 normalized synthetic Gaussian vectors, 16 clusters, 1024 dimensions,
24 fixed-seed queries. Reference is exact cosine top 20, not relevance labels.
Timings are CPU ranking only, excluding file validation, I/O and model calls.
Build time includes signature packing and copying vectors: 68.204 ms.

| Candidates | Mean recall@20 | Minimum recall@20 | Query ms | Build + query ms |
|---:|---:|---:|---:|---:|
| 32 | 0.6813 | 0.55 | 2.968 | 71.172 |
| 64 | 1.0000 | 1.00 | 4.642 | 72.846 |
| 128 | 1.0000 | 1.00 | 8.554 | 76.757 |
| 256 | 1.0000 | 1.00 | 15.698 | 83.901 |
| 1024 | 1.0000 | 1.00 | 57.506 | 125.709 |

Median exact ranking: 58.490 ms.
All full-budget rankings match exact. Low budget loses recall; one-shot
index construction outweighs the saved scoring time. No production speed
or quality promotion. The synthetic clustered geometry favors sign sketches;
real Qwen embedding recall was not measured because the GPU was occupied.
Persistent index reuse, independent relevance and representative embeddings
remain separate gates. Retain the exact default and refuse ANN with hybrid RRF.
