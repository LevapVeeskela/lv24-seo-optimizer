# Semantic knowledge search: real local-model functional smoke

Synthetic fixture from tests/unit/test_evidence_graph.py, 13 nodes,
26 edges, explicit immutable artifact creation and source verification.
Qwen3-Embedding-0.6B Q8_0, llama.cpp v1.1.1 CUDA, model digest in report.
Query "noindex canonical", limit five, lexical / cosine / RRF.

| Method | Candidates | Local calls | Elapsed s |
|---|---:|---:|---:|
| Lexical | 6 | 0 | .0047 |
| Cosine | 13 | 2 | .3732 |
| RRF | 13 | 2 | .1329 |

All searches returned matched source and unchanged SQLite file hashes;
embedding dimensions 1024. Sequential single-run timing includes warmup
effects; not a latency or ranking-quality benchmark. No live workspace,
cloud calls, vector persistence or model promotion. Script expects the
verified loopback model alias seo-qual-embedding on port 18090 and a fresh
report path. Copy it to a temporary .py file and execute from repo root.
