# Explicit persistent vector scale: 256 nodes

Actual evidence graph from two synthetic crawls of 30 pages with
canonical/noindex observations and local triage. 256 nodes, 404 edges.
Qwen3-Embedding-0.6B Q8_0, llama.cpp v1.1.1 CUDA, 1024 dimensions.
Model SHA-256 verified before start; script requires a trusted local
embedding server with the alias seo-qual-embedding on port 18090.

32 batches of eight inputs, 1.512 s index construction, 5577119 bytes.
Three queries, cosine and RRF, two repetitions each: 12 searches,
0.266--0.317 s including source and cache checks; one model call per
query (query plus compatibility probe). All rankings repeatable;
source DB, index and cache SHA-256 unchanged. A 257-node graph is
rejected before inference, and the default 64-node build remains.

No ANN, independent relevance, model revision attestation or
real-site performance claim. Timings are local diagnostic only.
