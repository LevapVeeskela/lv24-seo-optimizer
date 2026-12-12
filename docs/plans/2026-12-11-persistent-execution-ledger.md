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

## Increment 5 — guarded local interrupted-job reconciliation

Schema 17 binds a newly claimed managed crawl to an independently locked
SQLite guard file, its filesystem identity and the exact workspace file
identity. The random owner token stays in memory; only its digest is
recorded. The executor holds BEGIN IMMEDIATE on the guard from before
claim until after its synchronous crawler and both Store contexts unwind.
This is a lifetime scope, not a PID lookup or a lease timeout heuristic.

    lv24-seo job recover-inspect ID --config seo.toml --json
    lv24-seo job recover-failed ID --request-sha256 SHA --confirm-local-interrupted --config seo.toml --json

The explicit recovery operation requires an exact expired active job
identity, its schema-17 guard binding, the original files and marker,
and exclusive acquisition of the guard without waiting. It rechecks the
binding under a workspace write transaction while holding the guard,
then records failed and a durable reconciliation timestamp atomically.
A linked committed run and checkpoint are preserved. It never asserts
successful completion, starts a network request, requeues or retries.
A subsequent submission is a separate deliberate action. The inspection
exposes the reconciliation audit, but is not itself recovery authorization.

Only trusted local filesystems with SQLite locking and stable file identity
are supported. Do not use this operation on shared/network storage, across
WSL and host accessing the same workspace, or during backup/restore/file
replacement. The confirmation flag explicitly asserts this precondition;
network mount detection is not comprehensive. Missing, copied/replaced or
busy guards and pre-schema-17 claims fail closed. Guard files are retained
in the workspace's .seo.sqlite3.execution-guards directory, including
unclaimed artifacts from a failed claim attempt; do not remove them while
jobs are active. Backup copies may lack the original guard identity and
are not recoverable by this mechanism. Retention/garbage collection is
not implemented. No arbitrary worker kill, MCP or Desktop recovery-write
surface is added. Native platform qualification remains required.

Tests use synthetic workspaces, an abrupt subprocess exit, live subprocess
refusal, explicit CLI consent, eight concurrent recovery attempts, missing
and copied guards, and retained linked-run evidence. No production migration.

## Increment 6 — bounded concurrency and process-loss qualification

The automated tests in tests/unit/test_job_concurrency_qualification.py
exercise independent SQLite Store connections, not a mocked ledger.

* Twelve threads contend in eight synchronized rounds (96 submissions
  and 96 claim attempts). Each round has one exact request digest and
  requires exactly one queued identity, one owning claim and one
  terminal result. All other claims are refused. The final database must
  contain eight jobs and eight guard bindings, pass integrity_check and
  have no foreign-key violations.
* A separate Python subprocess runs the real managed serial crawler
  against a synthetic httpx transport and exits via os._exit(73) after
  crawl persistence but before the terminal job receipt. The parent
  verifies a held active identity, the actual committed run and
  checkpoint (three HTTP requests), then uses an injected clock beyond
  the stored lease. The explicit guarded reconciliation must retain
  exactly that run, record the failed outcome and audit, and start no
  replay. The clock injection does not alter the stored lease.

This is bounded regression coverage, not a production throughput or
endurance SLA. It does not qualify network mounts, backup/restore of
active guards, native Desktop, or public-site acquisition. Local
Windows execution on the schema-17 main source ae350e6 passed both
tests; hosted multi-platform checks remain required.


## Increment 7 - explicit terminal guard retention

Schema 17 guard bindings and reconciliation receipts are preserved. An
operator may move a specific released terminal guard to the same
workspace's guard directory under retired/:

    lv24-seo job guard-archive ID --request-sha256 SHA --confirm-local-offline --config seo.toml --json

Stop all workspace workers and other access before invoking this local
maintenance command. It requires the exact terminal job and request,
the original workspace and guard identities and marker, and a
non-waiting SQLite lifetime-lock probe. Missing, busy, replaced,
ambiguous and active guards are refused. The archive is idempotent if
the exact original is already there. The ledger and audit are unchanged;
the guard is moved on the same filesystem, not deleted. No scan or
automatic removal of unbound guard files is performed. Do not run on
shared storage or during backup/restore. The operation does not claim
worker termination, release active identities or authorize replay.
Keep the entire guard directory, including retired evidence, in the
operator's retention inventory. This is not a disk-space reclamation
policy; unbound-file cleanup requires a separate offline protocol.
