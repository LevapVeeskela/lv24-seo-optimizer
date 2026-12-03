# ADR-0010: Durable automated Bing and IndexNow batch dispatch evidence

Status: proposed, milestone 0.16 / R2.

Extend ADR-0009's schema 8 without a migration or new dependency. Bind ordered URL membership
to the existing parent claim. Commit the entire contiguous chunk's dispatch intent before invoking
a provider adapter. Accept only a receipt covering the entire active chunk. Commit aggregate
acceptance, per-URL journal states and local indexing-state projections together, before any next
dispatch. Bing submits at most 500 URLs per chunk and rechecks provider quota in its adapter.
Require the documented Bing d:null response, not an arbitrary HTTP 200 JSON body. IndexNow uses
one batch, retains the existing quota reservation and records accepted_pending as submission
acceptance only, not indexing or completed key validation. Journal accepted means a confirmed
aggregate submission acknowledgment, not a per-URL provider receipt or index verdict.

On ambiguity stop immediately, including Yandex. Preserve accepted prefix, unresolved chunk
and planned tail. Storage failure after a provider response leaves durable dispatching intent;
do not infer acceptance. Preflight errors inside a dispatched adapter are conservative unknowns.
A parent with incomplete items cannot be marked sent. Existing action/target-wide holds,
same-day key conflicts and operator reconciliation constraints remain in place. Direct provider
CLI/MCP calls do not participate in the automated attempt journal. No automatic safe resume,
per-item reconciliation, provider verification, exactly-once claim or global deduplication.
