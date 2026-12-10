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
Functional compatibility of two installed local models was checked in a
[synthetic smoke](../research/2026-12-10-agent-consensus/README.md); ranking quality remains unverified. Only connect a trusted local server: the
engine cannot verify model weights or prevent server-side forwarding.

## Explicit planner and reviewer adapters

```bash
lv24-seo report agent-review --previous-run 12 --current-run 13 --url https://example.com/a --planner MODEL_A --planner-port 1234 --reviewer MODEL_B --reviewer-port 1235 --strict --json
```

Omit the reviewer for a single model. Choose local (default), openai or
groq or mistral for each role. Cloud review requires explicit
`--allow-cloud-review` and the respective credential in
`LV24_SEO_OPENAI_API_KEY`, `LV24_SEO_GROQ_API_KEY` or `LV24_SEO_MISTRAL_API_KEY`. It may incur
charges. Fixed HTTPS destinations; no custom base URLs or port overrides,
environment proxy, redirects, automatic fallback or retries.
Compatible chat-completion models must return exact requested model
identity (choose a pinned model ID, not an alias that expands), JSON
object output, temperature 0 support, stop reason and consistent usage.
Cloud uses max_completion_tokens; OpenAI explicitly requests store=false
(which is not a retention-policy guarantee). See provider API references:
[OpenAI](https://platform.openai.com/docs/api-reference/chat/create),
[Groq](https://console.groq.com/docs/api-reference).
No live cloud qualification or free-tier guarantee.

At most two independently prompted selectors, both receiving the same
fixed catalogue of numbered action kinds, never site text, URLs, IDs,
credentials (except provider authentication headers), or the other
model's response. Distinct provider/model identities are required but
do not establish independence. All credentials preflight before model
calls; incomplete strict inputs skip calls. Evidence is rebuilt after
each call, including before reviewer invocation. Only the intersection
is retained, in catalogue order. Disputed IDs are explicit; no agreement
means no selected actions. Strict exit 5 marks disagreement. Invalid
responses and stale graph fail closed; no single-model fallback.
Each model has the legacy response/usage limits, total at most two calls
and 512 requested completion tokens. Reported token counts are checked
after inference. No provider writes, tools, site changes or execution.
The original deterministic and --local-model commands remain unchanged.

### Experimental typed context and deterministic priority check

Add `--evidence-context` to `report agent-review`. Both models receive
the same closed set of typed features: target kind, allowlisted SEO rule,
previous/current observation, local issue state, canonical graph distance
from root, task-state counts, evidence edge count and graph incompleteness.
Unrecognized enum values are unknown. No URLs, payloads, user prompts,
arbitrary task kinds, IDs or free-form evidence. The context digest binds
the ordered context to the same graph/catalogue; revalidated after each
call. Explicitly selecting context and a cloud provider sends these
derived SEO features to that provider and may incur costs.

Planner/reviewer instructions differ; neither sees the other's output.
Empty selection is explicit abstention; no consensus means strict exit 5.
Local contextual mode requires JSON Schema response_format support;
cloud retains JSON-object transport. Both still reject extra keys,
duplicates, out-of-range IDs, malformed output and budget violations.
No retry or fallback on unsupported schema. Legacy mode unchanged.

Unanimity is not priority correctness. If an accepted selection includes
a lower-priority action but omits an available higher-priority action,
the result is priority_gap, with omitted IDs and strict exit 5. The
diagnostic selection is retained, no automatic substitution/execution.
The fixed catalogue priorities are observed failure, missing evidence,
resolution review, historical receipt; same-priority omissions are
not covered by this check. See [negative CUDA diagnostic](../research/2026-12-10-agent-context/README.md).
The contextual profile remains experimental, not quality-promoted.

Mistral uses the [native Chat Completion endpoint](https://docs.mistral.ai/api/endpoint/chat), JSON object response format and max_tokens (256). Explicit consent, exact returned model identity and token accounting are mandatory; no tool/connector parameters are sent. Transport tests use synthetic credentials and MockTransport, not a live paid request. Compatible model availability, billing and provider retention policies are not attested.

### Bind a review to a previously inspected catalogue

Pass both `--expected-graph-sha256 GRAPH_SHA` and
`--expected-catalogue-sha256 CATALOGUE_SHA` to agent-review to refuse a
stale snapshot before any model calls, including a cloud call. The hashes
are taken from the previously inspected deterministic action-plan. Both
are optional together for older callers, and must be exact lowercase
SHA-256 if provided. Existing post-call evidence checks still apply.
This is a snapshot identity check, not an authorization to act.
