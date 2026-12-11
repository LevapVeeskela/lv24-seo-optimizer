# Real 1024-node accepted-answer ANN diagnostic

Status: scoring incomplete; no promotion. The fixed single-tag v2 protocol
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
