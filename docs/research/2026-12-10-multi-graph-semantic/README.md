# Federated semantic retrieval: CUDA functional smoke

Eight verified SQLite graph artifacts, 84 graph-scoped nodes, Qwen3
Embedding 0.6B Q8_0 (verified model digest), llama.cpp v1.1.1 CUDA.
Three queries, lexical/global cosine/fixed RRF, two repetitions each.
18 searches with all source checks enabled; identical ranks within
each pair of repetitions. Lexical elapsed .034--.046 s, cosine
.673--.888 s, RRF .694--.765 s. Each semantic query encoded all
84 documents plus the query in 11 loopback requests; 1024 dimensions.
All manifest, index and source DB digests unchanged.

The zero lexical matches for resolution still yield semantic candidates;
these are not verified relevant results. No labelled relevance test,
cloud calls, vector persistence, ANN or real-site speed claim.
Reproduce with verified loopback alias seo-qual-embedding on port 18090.
