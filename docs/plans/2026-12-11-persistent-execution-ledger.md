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

## Increment 2 — foreground execution

Requires initialized schema 14. The digest binds effective crawl/project
configuration, workspace path, engine version, URL and page limit.

    lv24-seo job start --start https://example.com/ --max-urls 100 --config seo.toml --json
    lv24-seo job list --limit 50 --config seo.toml --json
    lv24-seo job run 1 --start https://example.com/ --max-urls 100 --config seo.toml --allow-network --json
    lv24-seo job status 1 --config seo.toml --json
    lv24-seo job cancel 1 --config seo.toml --json

Start only queues/deduplicates. Run needs exact original inputs and explicit
network consent. Status/list are query-only; list uses exclusive next_before_id
and current snapshots, not frozen inventory. Run enforces robots, serial
acquisition and 1000 pages maximum. An independent ledger connection checks
cancellation at crawler checkpoints (up to 4/s) and renews a 120s lease
approximately every 5s at checkpoints. Blocking acquisition cannot be
preempted. Cancel from a separate process. Abrupt Ctrl+C or process loss
may retain a held claim; no automatic takeover/retry. Monitor failure
requests stop and reports failure. Unexpected executor exceptions hold claims.
Successful terminal state is not complete coverage; inspect meta.truncated.
Cancelled crawl retains partial observations and exits 5. Late cancellation
can race with completion; request timestamp remains recorded.
No full result archive or durable result-run binding yet. Explicit queued
restart with identical inputs is supported, interrupted running jobs stay
held. No background worker or MCP behavior change.

## Increment 3 — atomic durable run link

Schema 15 adds execution_job_runs with unique job and run identities and
restrictive foreign keys. The managed crawl stores the link under the exact
owning claim in the same SQLite transaction as pages, issues and the crawl
journal. A rejected link rolls the whole persist transaction back. A
committed link remains visible through job status/list even if the worker
is lost before terminal status. The result_run_id is not proof of successful
completion, full coverage or safe replay. An interrupted active claim stays
held. No automatic recovery or retry is authorized by the link.

Schema 14 read-only status remains supported without result_run_id. Schema
15 status returns null when no result was linked; historical runs are not
guessed or backfilled. Upgrade only through the normal workspace migration.
The job.durable_run_link.v1 capability declares the interface, not that
every workspace has migrated. Existing unmanaged crawls are unchanged.
The full service response is not archived; the link identifies durable
crawl observations. No progress or MCP background execution yet.

Tests cover committed link after simulated loss before terminal receipt,
actual synthetic crawler success and cancellation, forged ownership,
duplicate links, non-crawl run rejection, atomic rollback, reopen, and
additive schema 14 to 15 migration. No public-site acquisition.

## Increment 4 — durable checkpoints and recovery inspection

Schema 16 adds a per-job progress checkpoint. Only the verified current
claim may record it while the lease is valid. Phase and counters cannot
regress. The serial crawler records acquiring, analyzing and persisting
phases; writes within a phase are throttled to at most once a second,
with phase transitions recorded immediately. observed_pages counts
completed page observations (including blocked/error observations), not
successful fetches or persisted rows. http_requests is the actual
fetcher counter, including discovery. The checkpoint is not a guarantee
of coverage or ETA. The persisting phase means persistence is being
attempted; only result_run_id and terminal state establish the separately
committed evidence. Checkpoint failure stops further acquisition and
reports a monitor failure; no automatic retry. A blocking call cannot
be preempted. Historical schema 14/15 status remains read-only compatible;
no checkpoint is fabricated for historical rows.

    lv24-seo job recover-inspect ID --config seo.toml --json

The inspection returns a single read-only snapshot of the job, its linked
crawl run if present, and one of queued_not_claimed, active_lease,
expired_with_committed_run, expired_without_committed_run, terminal.
It is NOT a recovery apply operation: worker_stop_confirmed and
replay_authorized are always false. Active identity remains held even
when the lease has expired and a run was committed. No PID matching,
lease takeover, replay, release, or provider write is authorized.
Verified cross-process worker-stop evidence and explicit reconciliation
remain future work. No production workspace was migrated.
