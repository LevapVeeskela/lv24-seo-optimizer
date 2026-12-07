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
