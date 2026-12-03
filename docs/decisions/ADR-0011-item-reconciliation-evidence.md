# ADR-0011: Append-only operator item reconciliation evidence

Status: proposed, milestone 0.16 / R2.

Schema 9 adds an operator attestation overlay to the immutable dispatch journal of ADR-0009/0010.
The operator must stop all workers, independently verify the exact attempt's outcome, and supply
an evidence reference (not secrets). Compare exact claim timestamp, item ordinal, URL, state and
dispatch/result timestamps before appending a single attestation per item. A planned item can
only be attested not applied. The engine does not verify external evidence or terminate workers.
Atomically move a pending parent to unknown_outcome and append the audit. Failed audit writes
roll back the fence. Late workers cannot dispatch or journal new results using the fenced claim.

Keep original receipt and dispatch states unchanged. Classify items as do_not_replay,
attested_no_effect, no_dispatch_intent or unresolved; none of these categories authorizes dispatch.
The parent remains held. Once an item attestation exists, whole-operation reconciliation cannot
bypass the overlay. No automatic expiration, retry, release or mixed-outcome finalization.
The next increment must implement a separately confirmed, attempt-bound safe resumption
procedure, including parent settlement, quota admission and immutable exclusion of accepted items.

Inspect with indexing write-attempts --attempt-id ID --json. Use indexing reconcile-item --help
for local attestation. No provider calls, no production migration. Older binaries must not be
used against an upgraded workspace.
