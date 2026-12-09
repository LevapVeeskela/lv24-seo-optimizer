# Frozen lexical baseline

Fixture, judgments, implementation and protocol frozen at
`79308ae5cea832586a5ceb462414fe8edeec2363` before evaluation.
24 synthetic passages / 24 queries, K=5, SQLite 3.49.1.
Manifest SHA-256 (Git LF bytes):
`0e38f9fd7faa52dd35b7abbe0e71ff50d715162be5be64d9b10994289bc541f1`.

| Group | Queries | Recall@5 | MRR@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| Exact | 8 | .9375 | 1.0000 | .9783 |
| Paraphrase | 8 | .6042 | .3563 | .4063 |
| Multilingual | 8 | .0417 | .1250 | .0303 |
| Overall | 24 | .5278 | .4938 | .4716 |

See [all rankings and metrics](result.json) and [protocol](protocol.md).
Exact terminology is well served by this baseline; paraphrase and
cross-language queries expose major limitations. The fixture was
authored with labels; this is neither independent real-site evaluation
nor a representative held-out benchmark. No post-result tuning.

Local encoder not evaluated: no listening server at the standard
1234/11434 ports at the check; no model loaded or downloaded.
Mock adapter tests exercise the pipeline, not model quality.
Embedding metrics and delta remain null. No promotion or semantic
superiority claim.

Reproduce from the exact committed manifest bytes (Git LF); run
`geo retrieval-benchmark --manifest manifest.json --k 5 --json`.
A checkout with different newline bytes changes the input SHA; parsed
documents/queries remain identical. Compare SQLite version and rankings.

## Frozen-corpus encoder follow-up (2026-12-10)

The original lexical-only observation above remains unchanged. The exact
manifest from commit 79308ae5 was rerun through the qualified 0.18.0 Windows
sidecar (JSON-mode wheel 5d41a9b) with the official
[Qwen3-Embedding-0.6B-GGUF](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF)
Q8_0, revision `370f27d7550e0def9b39c1f16d3fbaa13aa67728`, SHA-256
`06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439`.
The interrupted download was resumed with bounded Content-Range validation;
final size (639150592 bytes) and digest matched. Stock llama.cpp v1.1.1 CUDA,
last pooling, 1024 dimensions, raw input with no task prefix, local loopback
only. All 24 queries, K=5, 6 encoder batches; wall time 2.468 s including CLI
startup, excluding model download/load. Lexical metrics reproduced exactly.

| Group | FTS5 nDCG@5 | Qwen3 nDCG@5 |
|---|---:|---:|
| Exact | .9783 | .9566 |
| Paraphrase | .4063 | .9248 |
| Multilingual | .0303 | .8320 |
| Overall | .4716 | .9044 |

Recall@5 .5278 -> .9028; MRR@5 .4938 -> .9514; nDCG delta +.4328.
All query rankings, runtime provenance, model hash and limitations are in
[embedding-qwen3-q8-result.json](embedding-qwen3-q8-result.json).
No tuning or changed labels. This authored, tiny corpus is not independent
real-site evaluation; exact-query quality is slightly lower with the encoder.
No promotion or production default change. A hybrid method and independently
judged corpus are separate research gates. The runtime was stopped after testing.

Reproduce with the exact frozen manifest bytes and a trusted local server:

```
llama-server -m Qwen3-Embedding-0.6B-Q8_0.gguf --alias seo-qual-embedding --host 127.0.0.1 --port 18090 -ngl 99 -c 8192 -b 8192 -ub 8192 --embedding --pooling last -np 1
lv24-seo geo retrieval-benchmark --manifest manifest.json --k 5 --local-embedding-model seo-qual-embedding --local-embedding-port 18090 --json
```
