# Multi-graph persistent cache functional comparison

Eight synthetic verified SQLite graphs, 84 nodes, 1024 dimensions,
Qwen3-Embedding-0.6B Q8_0 and llama.cpp v1.1.1 CUDA. Eight caches
built in 1.676 s total, 14 requests, 1831180 bytes. Three queries,
cosine and RRF, two repetitions per mode (24 searches). Matched
rankings within every query/method across modes and repeats.
Median on-demand 1.139 s (11 requests); cached 0.334 s (2 requests,
8 probes plus query); 3.41x diagnostic speedup. Optional source
checks enabled. All source/index/cache/manifest hashes unchanged.
No independent relevance, maximum-size or revision attestation.
