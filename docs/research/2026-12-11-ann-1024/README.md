# Real 1024-node accepted-answer ANN diagnostic

Status: scoring complete and independently verified; no promotion. The fixed single-tag v2 protocol
acquired 1024 real query/document pairs, including the exact 192-pair prefix
and 832 new distinct pairs. The combined-tag acquisition failure is retained.
The original CPU scoring session stopped without a result artifact; no vectors
could be recovered from that attempt. The scoring-interruption record binds
the server log but does not infer the termination cause.

Use reproduce-resumable-v2.py.txt with protocol-v2.json, the exact frozen
w4-ann-1024-v2-corpus, pinned llama-server executable and model, a dedicated
w4-ann-1024-checkpoints-v2 output directory, and the original
w4-ann-1024-checkpoints predecessor directory containing exactly two batches.
The research-only HTTP timeout is 60 seconds instead of the production
15 seconds, with the same model, CPU threads, 8-input batches, normalization
and response validation. The transport amendment was frozen before resuming;
the first 16 valid vectors are imported and checked against the predecessor
identity and batch digests. Do not change either script once checkpoints exist.

Each invocation advances a bounded portion (up to 128 new vectors, or up to
128 query rankings after the full vector inventory is available). A 240-second
soft loop budget stops scheduling new batches or rankings; an in-flight batch
has its own bounded client timeout. Verified checkpoints are published atomically
without overwriting, using same-directory hard links. Exact input hashes,
model/runtime/script/module identities and normalized vector shape are checked
before resumption. Keep one invocation active at a time; the fixed loopback
port must be free. No production runtime, cloud or GPU is used. Result JSON
is published only after all 2048 vectors and 1024 query ranking groups pass
validation. An exit 0 with PARTIAL_EMBEDDING or PARTIAL_RANKING is not a
completed experiment. If interrupted, retain checkpoint and log files and
resume the same arguments, not a new uncheckpointed run.

Checkpoint smoke checks use the exact functions extracted from the reproducer:
hash mismatch, no-overwrite, input mismatch, zero/nonfinite vectors, forged
overlap and full-coverage rank mismatch are refused. On 2026-12-11, separate
local validation confirmed 48 contiguous normalized vectors, including the
unchanged 16-vector predecessor prefix. This is a progress observation,
not an ANN result. The final report must separate all, initial and new
cohorts; one accepted-answer positive per query, alternatives unjudged.

## Completed result (2026-12-12)

All 2048 vectors, 256 embedding requests, 1024 query groups and 10240
ranking records completed on CPU. The independently implemented
verify-final.py.txt read each original checkpoint, recomputed input
hashes, vector norms, all cosine rankings and sign-sketch shortlists,
all metrics and the 30 summary rows. Full-budget rankings equal exact
rankings for all 1024 queries. verified-result.json binds the original
local result and checkpoint inventory SHA-256; it contains no source
texts or vectors. Full original artifacts remain local in the frozen
corpus/checkpoint directories.

| Candidates | Recall@5 | Mean overlap@5 | Median rank ms |
|---:|---:|---:|---:|
| 8 | 0.5732 | 0.8262 | 1.086 |
| 16 | 0.5801 | 0.9434 | 1.519 |
| 32 | 0.5859 | 0.9854 | 2.381 |
| 64 | 0.5889 | 0.9986 | 4.192 |
| 128 | 0.5889 | 0.9996 | 7.807 |
| 256 | 0.5889 | 1.0000 | 14.877 |
| 1024 | 0.5889 | 1.0000 | 56.488 |
| Exact | 0.5889 | 1.0000 | 56.577 |

At 64 candidates the aggregate recall, MRR and nDCG equal exact,
while the mean overlap is 0.9986, not perfect. Median ranking-only
latency is about 13.5x lower than exact on this run. At 256 candidates
the top-five sets all match exact. Initial 192 and new 832 cohorts have
exact recall 0.5521 and 0.5974 respectively. This is not an
end-to-end speedup: embeddings required 1356.88s, and timing includes
different resumed sessions under local load. Accepted answers are
known positives; alternatives are unjudged. This completed diagnostic
does not promote ANN, establish expert relevance, or tune thresholds.
Exact ranking remains the default. The original combined-tag and
uncheckpointed failures remain part of the research record.

## Windows checkout byte identity

The frozen JSON and Python research scripts in this directory use LF checkout
via .gitattributes, even when core.autocrlf=true. Use a fresh checkout of the
revision containing that rule (or re-extract the original Git blobs into a
separate directory if using a historical revision). Do not rewrite the frozen
hashes, scripts, corpus or checkpoints to compensate for CRLF conversion.
The regression test tests/unit/test_frozen_ann_evidence.py checks the original
protocol, reproducer and verifier SHA-256. A scoring resume also requires the
original pinned module, model, runtime and local corpus/checkpoint identities;
this checkout rule alone does not qualify a new scoring environment.
