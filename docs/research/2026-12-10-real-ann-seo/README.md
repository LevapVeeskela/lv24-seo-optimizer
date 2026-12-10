# Real Qwen ANN diagnostic on frozen SEO accepted-answer labels

Reuses the independently sourced Webmasters Stack Exchange accepted-answer
corpus from [0.18 qualification](../2026-12-10-final-018/README.md).
The frozen manifest SHA-256 is
87eff9d2812ec9603b1879d136116df29e09d80038e05d207266266ea5cd6d23.
No new web requests, label changes or selection based on observed scores.
Original content stays local; only IDs, rankings and metrics are retained.
The existing independent-retrieval.json preserves the earlier baseline.

Qwen3-Embedding-0.6B Q8_0, verified SHA-256
06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439.
llama.cpp 9294 (0f3cb3fc8), CPU only (device none, ngl 0), 4 threads,
pooling last, raw input. 64 texts, 8 requests, 1024 dimensions, 65.808 s.
Index build 2.548 ms. Ranking timings exclude inference and loading.

| Profile | Recall@5 | MRR@5 | nDCG@5 | Overlap with exact@5 | Median rank ms |
|---|---:|---:|---:|---:|---:|
| Exact | 1.00000 | 0.92969 | 0.94761 | 1.00000 | 1.775 |
| ANN 5 | 0.96875 | 0.92188 | 0.93415 | 0.77500 | 0.384 |
| ANN 8 | 0.96875 | 0.92188 | 0.93415 | 0.89375 | 0.428 |
| ANN 16 | 0.96875 | 0.92188 | 0.93415 | 0.98750 | 0.851 |
| ANN 32 | 1.00000 | 0.92969 | 0.94761 | 1.00000 | 1.648 |

Full candidate coverage matches exact rankings on every query. A known
accepted answer is lost even at half the candidate corpus. Exact stays
the default. No threshold tuning, statistical superiority, model promotion,
SEO factual accuracy or end-to-end speed claim. This corpus is small and
does not measure representative multi-graph retrieval at 1024 nodes.
Alternative answers are unjudged. The diagnostic is not an expert-adjudicated
relevance study or a fresh holdout. CPU server was terminated and loopback
health refused after cleanup.

To reproduce, use the original frozen local manifest, the verified model,
and a trusted local embedding server on the declared port. Run the
retained script from the source checkout. Do not fetch a fresh mutable
Stack Exchange selection and call it the same benchmark.
