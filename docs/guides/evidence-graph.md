# Typed crawl evidence graph (development)

The first Knowledge Graph increment is a bounded read-only projection of
two explicitly selected crawl runs, not a new persistent graph database.
It answers a multi-hop question: which canonical neighbors and rule
observations relate to this URL, which local records share their identity,
and was an explicit resolution recorded against exactly these observations?

```bash
lv24-seo report evidence-graph --previous-run 12 --current-run 13 --url https://example.com/a --depth 2 --limit 30 --strict --json
```

Use a backed-up workspace initialized by the candidate engine (schema 13).
The graph command does not create, migrate or write a database. Both runs
must satisfy the existing finding-lifecycle evidence validation, including
same property, origin, start URL, policy, crawl settings and chronological
nonoverlap. The root must be listed in at least one of the selected runs.
It need not be the latest run: this is historical analysis, never an apply
plan. All reads occur within one query-only transaction.

## Nodes and provenance

- `crawl_run`: run ID, timestamps, evidence fingerprint and scope coverage.
- `page`: exact URL and minimum distance in the selected same-origin
  canonical neighborhood (incoming and outgoing declarations).
- `finding`: property/URL/rule identity and the pairwise projected state
  (null when no finding transition exists). Only the two supported
  noindex/canonical rules are observed.
- `issue` and `task`: current local identity/state, not the state at crawl time.
- `resolution_receipt`: historical explicit action, its plan fingerprint
  and application timestamp. A historical task reference can be included
  without asserting its current state.

Edges have a typed relation and a source_kind. Stored crawl observations
carry snapshot hashes, run identity or a link to the corresponding run
node. Canonical edges are declarations, not search-engine canonical
selection. Rule observations distinguish fail, pass, not_evaluated and
suppressed. Local issue/task identity edges are not execution evidence.
Receipt edges record issue resolution/task verification and link both
exact evidence runs. Receipt fingerprints, identities and selected
observation metadata are checked before linking. A prior receipt does
not override a current open issue or task after recurrence.

## Bounds and interpretation

Depth 0..3, at most 30 page nodes (configurable via --limit), 500
canonical edges, five current tasks per finding, plus the corresponding
rule/run/issue/receipt nodes. Node/edge IDs are stable hashes within the
workspace context, not globally unique database identities. JSON arrays
are deterministically ordered. Missing same-origin target snapshots are
represented as unobserved page nodes, never queried for current local
records. Outside-origin declarations are counted but not expanded or
joined. Explicit depth boundaries are reported and are not truncation by
themselves. Unknown evidence, cap omissions and incomplete pairwise
coverage produce strict exit 5. The graph is never site-wide complete.
Local current states are read separately from historical observations.

No raw HTML, issue detail or task payload is exported. URLs may contain
query parameters; review before sharing. No provider calls, model,
FTS, persistent graph index, automatic actions or external service.
The evidence hashes detect inconsistency, not malicious tampering.
Persistent indexing/retention, broader relations and semantic query
evaluation remain future work.
