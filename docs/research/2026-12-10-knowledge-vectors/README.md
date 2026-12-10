# Persistent vector cache: local CUDA functional equivalence

Qwen3-Embedding-0.6B Q8_0, llama.cpp v1.1.1 CUDA, 13-node synthetic
evidence graph, three queries, cosine and RRF, on-demand versus cached.
All six ranking comparisons matched exactly. Cache 283336 bytes,
1024 dimensions, 2 build requests, build 0.3504 s.
Each cached search used one local request (query and first-document
probe) versus two for on-demand search. Source DB, FTS index and vector
artifact hashes unchanged throughout. No real-site relevance claim,
revision attestation or performance guarantee. Raw report retains timings
and identities; reproduce with the verified loopback alias and fresh path.
