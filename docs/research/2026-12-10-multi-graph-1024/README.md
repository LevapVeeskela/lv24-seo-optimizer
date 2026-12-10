# Maximum aggregate persistent vector corpus diagnostic

Four distinct root snapshots of the same synthetic 30-page source,
256 nodes and 404 edges each. 1024 graph-scoped identities and 1616
graph-scoped edges, including repeated historical evidence, not 1024
distinct pages. Qwen3-Embedding-0.6B Q8_0 (verified SHA-256), stock
llama.cpp v1.1.1 CUDA, 1024 dimensions. Source d6362d0.
Four caches: 22,308,476 bytes, 128 requests, 6.528 s total build.
Three queries, cosine and RRF, two repetitions each: 12 searches.
One model request per search (four probes and query), source check
enabled. Median 1.259 s, range 1.112--1.440 s, ranks repeatable.
All input file hashes unchanged. A fifth 256-node graph (1280 total)
was refused by the aggregate node limit before its nonexistent
vector file could be loaded. No network except loopback inference.
No ANN, independent relevance, distinct-site or memory-ceiling claim.
