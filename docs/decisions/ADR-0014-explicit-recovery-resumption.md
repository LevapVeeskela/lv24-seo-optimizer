# ADR-0014: Explicit provider recovery resumption and linked retry

Status: proposed, milestone 0.16 / R2.

Expose the internal admission path of ADR-0013 through indexing resume-attempt. A local
preview reads the sealed manifest and exact configured action/target, renders the ordered
candidate plan and issues an expiring HMAC confirmation token. No provider call is made
by preview. Apply requires enabled indexing, explicit allow-write and a valid token;
verification precedes any provider preflight. Fresh quota and current submission caps
must admit every candidate; preserve the sealed order and never silently truncate.
IndexNow additionally validates current key location and atomically reserves the exact
candidate count. Bing/Yandex provider quotas remain external observations, not globally
reserved budgets.

Use existing automated Bing/Yandex/IndexNow execution paths and durable dispatch/receipt
journal, not a parallel implementation. Transfer the source hold and create the successor
atomically. An ambiguous response stops dispatch; confirmed receipts and the unattempted
tail remain inspectable. Repeating a completed source returns duplicate without preflight
or mutation; an unresolved successor must be inspected, never blindly retried. Result
acceptance does not prove indexing.

A linked successor sealed all_no_effect must retain its target-wide hold and original
claim timestamp until another explicitly confirmed atomic handoff. This prevents normal
scheduling from replaying earlier confirmed items between linked attempts. Whole-operation
reconcile-write is disabled for linked successors; use item attestations and settlement.
An unlinked all-no-effect attempt still settles to failed_safe as before. Historical linked
attempts already released by older binaries cannot be silently re-held or resumed; fail
closed and require separate review. Schema 11 is unchanged.

The operator must independently verify evidence, stop all writers during reconciliation
and settlement, and review the exact new candidate plan. Existing holds and per-attempt
membership are not global deduplication: direct calls, other targets/workspaces, ordinary
future scheduling after the chain completes and older writers remain outside the guarantee.
No automatic provider verification, automatic retries or live provider tests.
