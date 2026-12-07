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
shell command. No external model inference occurs in this module.
A later adapter will require explicit consent, bounded time/token/tool
budgets and separate adversarial evaluation.
