# ADR-0008: Durable provider write claims and operator reconciliation

Status: proposed, milestone 0.16 / R2 safety increment.

Provider mutation and local SQLite commit cannot be atomic. A timeout or exception after
dispatch does not prove non-execution. Releasing pending rows enables duplicates.

Use the existing sends table with channel=write only. Claim in an independent BEGIN IMMEDIATE
transaction by action, target, and idempotency key; refuse different plan digests for an existing key.
Legacy collisions are preserved and blocked, not arbitrarily resolved. Delivery channel semantics
are unchanged. Require a file-backed workspace ledger and a wired executor before apply; dry
runs remain available. After execution starts, exceptions retain an unknown_outcome claim, even
if a provider error might have been safe. Preserve typed provider details, set retryable=false,
and require reconciliation while retaining diagnostic guidance. A crash before journaling leaves
pending, which is also unsafe to replay. If the success journal cannot be committed, report unknown
rather than applied. Only sent claims return duplicate. Unresolved claims hold all new keys for
the same action and target, including forced or next-day scheduled writes.

Schema 7 adds write_reconciliations. An operator can inspect claims and record a verified
entire-operation outcome, binding the exact key, digest, original status and attempt timestamp.
The operator MUST stop all write workers, including older engine instances, and independently
verify provider evidence. The engine records the attestation, not an independently verified
provider receipt. Confirmed application resolves to sent; proven non-execution resolves to
failed_safe, which permits a same-plan attempt with a valid confirmation token. A compare-and-swap and audit
insert commit together. Evidence references must not contain secrets. No expiry or blind release.

This deliberately errs on the side of preventing repeated side effects. A same-day scheduler
key refuses a changed plan rather than treating it as the original operation. Confirmed,
disjoint new batches within a day require a future per-URL reservation design. For a partially
failed Yandex batch, preserve confirmed per-URL successes and retain the uncertain batch claim.
Partial or still unknown outcomes cannot be resolved by this whole-operation tool. Distinct
actions, target aliases, separate workspaces, provider-side retries and old engine instances
are not globally deduplicated. Stop old writers before upgrade and do not downgrade a live
workspace. Provider-specific receipts, per-URL recovery, cross-action URL identity and durable
quota reservations are follow-up work. No exactly-once external guarantee.
