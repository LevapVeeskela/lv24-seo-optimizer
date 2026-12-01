# ADR-0009: Journal individual automated recrawl dispatch attempts

Status: proposed, milestone 0.16 / R2 evidence increment.

## Problem

The whole-operation write ledger (ADR-0008) preserves ambiguity but not ordered URL membership
or the boundary between a never-dispatched URL and a possibly accepted request. A process
failure after provider acceptance can lose its response. A mid-batch quota exception previously
allowed an incomplete recrawl plan to be marked sent.

## Decision

Schema 8 adds indexing_attempts and indexing_attempt_items. Automated Yandex recrawl only:
create exact ordered, unique membership atomically with the parent claim, bound to action,
target, key, plan digest and the claim timestamp. No membership is synthesized for older
claims. A new attempt after audited safe failure gets a new ID; previous evidence remains.

Each URL transitions planned -> dispatching (durable commit before invoking the adapter) ->
accepted, already_queued or unknown_outcome. Dispatching after a crash is ambiguous, not
proof of transmission or nonexecution. Planned means the new journal never recorded dispatch
intent, not a global claim that the URL was never submitted by another client. The accepted
result requires a matching URL and nonempty task receipt. Already-queued is a distinct
provider response, not proof this attempt created a new task. Store normalized task ID,
quota remainder, timestamps and error code; no raw request headers or credentials.
Commit item outcome and indexing-state projection together. Failed writes must not erase
earlier receipts or fabricate accepted results.

Parent promotion requires all journaled URLs to have confirmed responses. Whole-operation
operator reconciliation refuses claims contradicted by planned or confirmed items. A quota
exception during dispatch retains ambiguity and the undispatched tail remains planned.
Existing action/target hold, same-day key rules, and explicit confirmation remain unchanged.

## Operator inspection

Use `lv24-seo indexing write-attempts --json` for attempts and
`lv24-seo indexing write-attempts --attempt-id ID --limit 100 --offset 0 --json` for membership.
The page metadata includes total/offset/limit/truncated. The journal is not a provider receipt
for ambiguous rows; compare the exact claim timestamp with write-ledger and reconciliation audit.

## Alternatives and limitations

Do not infer that quota rejection, absent search results or a process crash proves no effect.
Do not unlock a partial batch or replay individual items yet: audited per-item resolution,
safe resumption with new parent keys, and provider-specific verification require a separate
increment. Bing multi-call batches, IndexNow, direct CLI/MCP writes, aliases and cross-workspace
identity are out of scope. No exactly-once guarantee. Stop older writers before upgrade.
No new dependency, no external write in tests. Journal stores URL and task identifiers locally
in the SQLite backup; retention policy is a follow-up. Migration is additive.
