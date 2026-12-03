# ADR-0013: Atomic handoff of a sealed mixed recovery attempt

Status: proposed, milestone 0.16 / R2. Extended by ADR-0014.

Schema 11 records a unique source-to-successor link. The source must own the only unresolved
claim for its action and target and have a sealed mixed_held manifest. A recovery plan must
bind the exact attempt ID, snapshot hash, provider action, target and ordered candidate URLs.
The HMAC token covers that context. Membership is all-or-nothing, without accepted or
unresolved items. No arbitrary subset, reorder, different target, or force bypass.

In one committed transaction, reserve IndexNow's exact candidate count using the current
local quota policy, insert the successor claim and planned journal items, record the link,
and transition the source to recovery_transferred. The latter is not sent: the original
partial result stays visible. Any failure rolls back all writes and quota debit.
The reserved indexing-recovery:<source-id> key cannot be used by ordinary admission.
Concurrent or repeated handoffs cannot create another successor. A confirmed successor
returns duplicate; an unresolved one blocks replay and other writes for the same target.

The new WriteGate recovery path is an internal admission primitive tested with fake
executors. It is not yet exposed through an operator-facing provider resumption command.
A crash after transfer retains the pending successor; inspect and reconcile that exact
attempt, never reopen the source. A linked successor with all-no-effect settlement is
not automatically rearmed. Actual provider-specific resumption, fresh provider preflight,
safe retry of linked successors and end-to-end CLI/Desktop workflows remain open.
Direct provider calls, other workspaces, target aliases and ordinary future scheduling
are not globally deduplicated. No automatic verification or exactly-once claim.
