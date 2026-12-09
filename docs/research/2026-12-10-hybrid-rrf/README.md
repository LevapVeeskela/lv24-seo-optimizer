# Fixed hybrid RRF diagnostic

Same previously frozen 24 synthetic queries and 32 accepted Webmasters
Stack Exchange answer queries, exact manifest hashes retained in results.
Qwen3-Embedding-0.6B Q8_0, verified revision and digest in each report,
llama.cpp v1.1.1 CUDA, last pooling, raw inputs. Fixed equal-weight RRF,
constant 60, full bounded candidate depth, no parameter selection.

| Corpus | FTS5 nDCG@5 | Embedding nDCG@5 | Hybrid nDCG@5 |
|---|---:|---:|---:|
| Synthetic | .47161 | .90445 | .75713 |
| Accepted-answer | .85249 | .94761 | .92380 |

Synthetic exact-query nDCG improves over embeddings (.95656 -> .97377),
but paraphrase and multilingual groups regress. The embedding-only
baseline wins overall on both corpora. Retain the negative result.
Do not promote this fusion policy or adjust weights on the same fixtures.
The labelled accepted-answer task has one known positive per query,
not exhaustive expert relevance or SEO accuracy. Raw texts are retained
locally with attribution; reports contain rankings and IDs only.

Reproduce with the original frozen manifests, the verified model and
`geo retrieval-benchmark --manifest PATH --k 5 --local-embedding-model
seo-qual-embedding --local-embedding-port 18090 --hybrid --json`.
