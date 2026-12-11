# W9 — persistent execution ledger, increment 1

Status: internal storage foundation only. Schema 14 adds an append-only
migration and execution_jobs table. It is not a running job manager.
The existing MCP/CLI interfaces and behavior are unchanged in this increment.

A job is keyed by a caller-supplied SHA-256 of an exact, canonical request;
the ledger never stores request bodies or credentials. A partial unique
index prevents two active rows for one kind and digest within a workspace.
Enqueue and claim each run in a short independent BEGIN IMMEDIATE transaction.
A worker gets a secret in-memory claim token; only its digest is persisted,
and neither is returned by status. The worker must own a dedicated Store
connection on its own thread. Network calls must not run inside ledger
transactions.

| State | Allowed next states |
|---|---|
| queued | running, cancelled |
| running | cancel_requested, succeeded, failed |
| cancel_requested | cancelled, succeeded, failed |
| cancelled/succeeded/failed | terminal |

Lease timestamps are UTC epoch seconds, based on the local wall clock.
An expired lease is a missing heartbeat, not proof of process exit.
No automatic lease takeover or restart is allowed, including after process
loss. An expired owner may record its actual terminal outcome, but cannot
renew the expired lease. Cancellation of a queued job is terminal without
execution; cancellation of a running job is only a request. A worker may
finish successfully after a cancellation request if it already completed.
A cancelled outcome requires a stop request and must be recorded by the
owner only after work and cleanup have actually stopped. The ledger itself
does not prove that cleanup occurred. Completion releases the active key,
so a later explicit submission can create a new job.

The current increment intentionally stores no executable payload, result
artifact, worker identity beyond its claim digest, progress, or automatic
recovery action. The caller must compute the canonical request digest.
The next increment must bind normalized request/config identities, a
bounded executor, durable status/result metadata, cooperative stop checks,
and an explicit recovery procedure. Then expose additive CLI/MCP commands
with generated schemas, preserve the old synchronous facade and extend
Desktop. Never claim timeout means cancellation or a stale lease means
safe retry.

Migration: existing schema 13 history remains intact. Finding resolution
now requires its schema-13 migration and rejects unknown future migrations
rather than insisting that 13 is the maximum version. A new engine opening
a workspace upgrades its schema; engines that do not support 14 cannot
open the upgraded workspace. Back up before upgrade and do not downgrade
in place. No production workspace has been migrated in this qualification.

Tests cover four independent concurrent SQLite connections, one active
identity and one owner, heartbeat/expiry, reopen, ownership, cancellation,
terminal outcomes, invalid identities, nested transactions and additive
migration. Existing finding resolution, future-schema and backup/restore
regressions must remain green. No new dependency.
