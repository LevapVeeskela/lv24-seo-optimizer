# Bounded review action plans (development)

The first orchestrator increment is deterministic and read-only. It is
not an LLM runtime, tool executor, autonomous agent or write authorization.
The engine builds a bounded catalogue from a freshly validated typed
crawl evidence graph. An external agent may select only listed action
IDs. The engine independently rebuilds the graph and catalogue before
validating such a proposal.

```bash
lv24-seo report action-plan --previous-run 12 --current-run 13 --url https://example.com/a --depth 2 --max-actions 10 --strict --json
```

All graph selection constraints apply. Depth 0..3, page limit 1..30,
action limit 1..20. Candidates have a deterministic ID, closed action
kind, target graph node ID, evidence edge IDs, human_review_required=true
and execution_authorized=false. Use the same selection in
`report evidence-graph` to inspect the corresponding nodes and edges.

The only allowed recommendation kinds, in fixed priority order:

1. review_observed_failure: explicit current failure of a supported rule.
2. collect_missing_evidence: unobserved page or not-evaluated rule.
3. review_resolution_candidate: explicit prior failure/current pass,
   pairwise resolved state, complete selected graph and existing open
   issue. This is a review candidate, not an eligible apply plan.
4. review_historical_receipt: historical receipt alongside an issue
   whose current state is no longer fixed.

Missing observations and cap omissions remain explicit. Suppression is
not a failure, and a protected issue is not a resolution candidate.
The action catalogue does not attempt to prioritize economic impact
or predict rankings. No model calls, external tool calls or writes.

## Untrusted selections

Supply a small local JSON file containing exactly these fields:

```json
{
  "version": 1,
  "graph_sha256": "COPY_GRAPH_SHA",
  "catalogue_sha256": "COPY_CATALOGUE_SHA",
  "action_ids": ["COPY_ONE_ALLOWED_ACTION_ID"]
}
```

Repeat the same command with `--proposal proposal.json`.
Both hashes must match the independently rebuilt current graph and
budgeted catalogue. IDs must be unique and belong to that catalogue;
empty selections, unknown IDs, duplicates, extra fields, arbitrary
commands, added arguments and oversized proposals are rejected.
Maximum 16000 proposal bytes. A changed local issue/task, evidence
or budget may invalidate a previously generated proposal.
Strict exit 5 indicates incomplete graph coverage or omitted actions,
even if a proposal is otherwise structurally valid.

A validated proposal authorizes nothing. The engine returns the
canonical action records, not agent-supplied commands. Human review
and the existing independent finding-resolution preview/apply
protocol remain separate. The graph is historical and not necessarily
the latest crawl. No site-wide completeness or live state claim.
Fingerprints are consistency checks, not signatures. Do not copy
untrusted HTML, URLs, query text or plan content into an executable
shell command. No external model inference occurs in the deterministic catalogue or
proposal validator.

## Optional local model selection

Explicitly opt in using the model identifier of a trusted, already
running OpenAI-compatible server (LM Studio, Ollama or llama.cpp if
compatible with the response contract):

```bash
lv24-seo report action-plan --previous-run 12 --current-run 13 --url https://example.com/a --local-model YOUR_MODEL_ID --local-port 1234 --strict --json
```

The same command works in PowerShell. --local-model and --proposal
are mutually exclusive. --local-port requires --local-model.
The endpoint is fixed to 127.0.0.1 /v1/chat/completions, with no
environment proxy, redirects, auth credentials, cloud fallback or
retries. Only a fixed instruction and numbered recommendation kinds
are transmitted; no URLs, site text, IDs, issue/task payloads or
user-defined prompts. The model cannot distinguish pages with the
same recommendation kind. This is intentionally a narrow selection
adapter, not an assessment of reasoning quality or a useful ranking
improvement over the deterministic order.

Maximum one model call, one returned choice, 20 candidate actions,
8000 request bytes, 64000 response bytes and 4096 content bytes.
Request max_tokens=256. Server-reported usage must contain nonnegative
integer prompt/completion/total counts, consistent totals, prompt
<=4096 and completion <=256. These are post-response checks, not a
hard tokenizer or runtime quota; a local server can ignore them.
HTTP connect timeout 3 seconds, other timeouts 10 seconds, cooperative
30-second response deadline; server computation may outlive the client.
Only a stop-completed assistant JSON object with a nonempty array
of unique allowed integer selections is accepted. Reject tools,
function calls, refusals, malformed or oversized responses, unknown
model IDs and over-budget usage. No raw model output is exported.

The engine maps numbers to canonical action IDs and independently
rebuilds the graph/catalogue using their original hashes. A stale
selection fails; even a validated one authorizes no execution.
Strict incomplete evidence and empty catalogues skip inference.
Errors never silently substitute a deterministic or remote model.
Mock tests cover adversarial transport/response/selection cases.
Actual compatibility, latency and ranking quality of installed local
models remain unverified. Only connect a trusted local server: the
engine cannot verify model weights or prevent server-side forwarding.
