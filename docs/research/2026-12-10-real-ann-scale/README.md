# Real accepted-answer ANN scale diagnostic (W4)

The original frozen protocol (0c12f81) required 96..192 pairs from up to four chronological question pages. Six successful public API requests returned 77 eligible pairs, below the minimum. Acquisition stopped with exit 1; no model inference. See acquisition-failure.json. The original protocol remains unchanged.

A separate, frozen extension (1e6029b) retained those exact 77 pairs and requested pages 5..12, at most 11 additional calls. It required 128..192 pairs, excluded all IDs from the prior 32-pair benchmark and deduplicated the initial cohort. Eight additional requests were sufficient for 192 pairs; all returned HTTP 200, no API backoff. The manifest identity and source links were committed in 5814783 before inference. Original texts and full author attribution remain in the local corpus directory; Git retains only source links, IDs, licence, transformation notes and hashes. Mutable pagination may omit records; this is not a representative SEO sample.

The fixed scoring reproducer uses Qwen3-Embedding-0.6B Q8_0 (verified model SHA-256), trusted loopback llama.cpp 9294, CPU only, 4 threads, 1024 dimensions, raw text, batch 8. Compare exact cosine with sign-sketch shortlist budgets 8/16/32/64/96/192; require full-coverage equality. Embedding time and rank-only times are separate. One known accepted answer per query; alternatives are unjudged. Do not infer expert relevance, factual correctness, or general production performance. No threshold tuning or production promotion.

Corpus acquisition and the fixed scoring run are complete. Results and limitations follow.

Reproduction: first run acquire.py.txt with the original protocol, previous frozen manifest and fresh local destination; the retained failure is an actual observation, not a promise that a later mutable API response yields the same corpus. Use acquire-extension.py.txt with protocol-extension.json, the prior manifest and exact first 77-pair corpus, and a fresh destination. To score the frozen final corpus, run reproduce.py.txt with protocol-extension.json, the local extended corpus directory, verified llama-server executable, verified GGUF and fresh output directory. Do not re-fetch mutable data and describe it as the same frozen dataset.

## Observed results

The scoring process exited 0: 384 texts, 48 local requests, 1024 dimensions,
212.186 seconds embedding and 18.211 ms index build. All 1152 ranking rows
were independently checked against the frozen gold identities; metric values,
overlap and median ranking latency were recomputed. Full coverage matched
exact rankings for every query. The owned CPU server was stopped.

| Profile | Recall@5 | MRR@5 | nDCG@5 | Mean exact overlap | Identical ordered top-5 | Median rank ms |
|---|---:|---:|---:|---:|---:|---:|
| Exact | .75000 | .59479 | .63321 | 1.00000 | 192/192 | 12.354 |
| ANN 8 | .75000 | .59557 | .63379 | .86667 | 93/192 | .738 |
| ANN 16 | .75521 | .59540 | .63486 | .95938 | 158/192 | 1.198 |
| ANN 32 | .75000 | .59479 | .63321 | .99583 | 189/192 | 2.174 |
| ANN 64 | .75000 | .59479 | .63321 | 1.00000 | 192/192 | 4.209 |
| ANN 96 | .75000 | .59479 | .63321 | 1.00000 | 192/192 | 6.276 |
| ANN 192 | .75000 | .59479 | .63321 | 1.00000 | 192/192 | 12.637 |

At 64 candidates the median rank-only latency is 2.94x lower than exact
on this corpus. This does not include embedding, loading, graph construction,
or end-to-end CLI time. ANN 8 gains and loses four known positives each;
ANN 16 gains two and loses one. Equal average recall can conceal changed
results. At 32 candidates three ordered top-five lists differ, despite equal
label metrics. All 192 ordered lists match at 64 and above on this sample,
not a guarantee on future corpora. The larger, distinct cohort is harder
than the prior 32-pair corpus; cross-cohort differences do not measure a
model regression. No statistical superiority, threshold promotion or
production change. Exact remains the default. The 1024-node production
ceiling has not been tested on a real labelled corpus.

Result SHA-256: 4a89fece01a887d7a40b5886ad59141ec6ad96e12d0bd7fd5669e18e01ca432f.
Runtime SHA-256: 3827a6b634a88073dc63b97edf6e0dc575d33ecf58268803ece0ed23216095fa.
Manifest, protocol and model identities in result.json.
