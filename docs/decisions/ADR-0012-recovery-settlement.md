# ADR-0012: Snapshot-bound indexing recovery settlement

Status: proposed, milestone 0.16 / R2.

Schema 10 records an immutable settlement manifest over the exact parent claim, ordered
dispatch journal and operator attestations. Preview is local and read-only; applying
requires explicit operator confirmation, stopped workers, a nonsecret evidence reference
and an unchanged SHA-256 snapshot. Any unresolved dispatch prevents settlement.
Planned items without dispatch timestamps are candidates only after all workers are stopped.
Accepted receipts and confirmed_applied attestations are excluded from recovery.

All-applied attempts settle the parent to sent. All-no-effect attempts settle it to failed_safe
and retain the original payload binding; a subsequent normal confirmed same-plan attempt
still undergoes the existing admission and quota checks. No quota refund is issued.
Mixed attempts remain unknown_outcome, with a sealed candidate manifest and no authorization
to dispatch. A later increment must atomically transfer the hold into a new linked claim;
never release the mixed parent first. Item attestations and whole-operation reconciliation
cannot overwrite or bypass a sealed manifest. Original dispatch history is unchanged.

The manifest and parent transition are atomic. CAS rejects stale previews and concurrent
settlements. No external provider verification, automatic retry, or global deduplication.
An operator must verify the entire relevant outcome and stop all workers, including old
engine instances. Normal future scheduling is not globally deduplicated by these records.
Do not downgrade an upgraded workspace. No actual provider calls are made by settlement.
