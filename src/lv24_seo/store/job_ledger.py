"""Persistent execution identities, claims and cooperative cancellation.

A lease expiry is evidence of missing heartbeats, not proof of worker death.
Active identities remain blocked until the owning worker records its outcome.
No network call, worker launch, or provider mutation is performed here.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lv24_seo.core.errors import CONFIG_INVALID, INVALID_INPUT, SeoError
from lv24_seo.store.db import SCHEMA_VERSION
from lv24_seo.store.worker_guard import (
    WorkerGuard,
    archive_released_guard,
    released_worker_guard,
)

_SHA = re.compile(r"[0-9a-f]{64}")
_PHASES = ("acquiring", "analyzing", "persisting")
_PUBLIC = (
    "id",
    "kind",
    "request_sha256",
    "state",
    "created_at",
    "updated_at",
    "lease_until",
    "cancel_requested_at",
    "finished_at",
)


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


@dataclass(frozen=True, slots=True)
class JobClaim:
    job_id: int
    token: str = field(repr=False)


class JobLedger:
    """Use a dedicated Store connection on the owning thread; no nested transaction."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.clock = clock

    def _now(self) -> int:
        return int(self.clock())

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[None]:
        if self.conn.in_transaction:
            raise _invalid("job ledger requires an independent transaction")
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            versions = {
                row[0] for row in self.conn.execute("SELECT version FROM schema_migrations")
            }
            if 14 not in versions or not versions <= set(range(1, SCHEMA_VERSION + 1)):
                raise SeoError(code=CONFIG_INVALID, message="execution jobs require schema 14")
            yield

    def _row(self, job_id: int) -> sqlite3.Row:
        if type(job_id) is not int or not 0 < job_id <= 2**63 - 1:
            raise _invalid("invalid execution job ID")
        row = self.conn.execute("SELECT * FROM execution_jobs WHERE id=?", (job_id,)).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise _invalid("unknown execution job")
        return row

    def _public(self, row: sqlite3.Row, now: int) -> dict[str, Any]:
        result = {key: row[key] for key in _PUBLIC}
        # Schema 14 ledgers remain readable without migration. Only schema 15 can link runs.
        if self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=15").fetchone():
            link = self.conn.execute(
                "SELECT run_id FROM execution_job_runs WHERE job_id=?", (row["id"],)
            ).fetchone()
            result["result_run_id"] = None if link is None else link["run_id"]
        if self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=16").fetchone():
            progress = self.conn.execute(
                "SELECT phase,observed_pages,http_requests,updated_at "
                "FROM execution_job_progress WHERE job_id=?",
                (row["id"],),
            ).fetchone()
            result["progress"] = (
                None
                if progress is None
                else {
                    "phase": _PHASES[progress["phase"]],
                    "observed_pages": progress["observed_pages"],
                    "http_requests": progress["http_requests"],
                    "updated_at": progress["updated_at"],
                }
            )
        result["lease_expired"] = row["lease_until"] is not None and row["lease_until"] <= now
        return result

    def status(self, job_id: int) -> dict[str, Any]:
        with self._transaction(write=False):
            return self._public(self._row(job_id), self._now())

    def list_jobs(self, *, limit: int = 50, before_id: int | None = None) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise _invalid("execution list limit must be 1..200")
        if before_id is not None and (type(before_id) is not int or not 0 < before_id <= 2**63 - 1):
            raise _invalid("invalid execution list cursor")
        with self._transaction(write=False):
            now = self._now()
            total = self.conn.execute("SELECT count(*) FROM execution_jobs").fetchone()[0]
            if before_id is None:
                rows = self.conn.execute(
                    "SELECT * FROM execution_jobs ORDER BY id DESC LIMIT ?", (limit + 1,)
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM execution_jobs WHERE id < ? ORDER BY id DESC LIMIT ?",
                    (before_id, limit + 1),
                ).fetchall()
            more = len(rows) > limit
            selected = [self._public(row, now) for row in rows[:limit]]
            return {
                "jobs": selected,
                "total": total,
                "truncated": more,
                "next_before_id": selected[-1]["id"] if more else None,
            }

    def enqueue(self, request_sha256: str) -> tuple[dict[str, Any], bool]:
        if not isinstance(request_sha256, str) or not _SHA.fullmatch(request_sha256):
            raise _invalid("expected exact execution request SHA-256")
        with self._transaction():
            now = self._now()
            existing = self.conn.execute(
                "SELECT * FROM execution_jobs WHERE kind='crawl' AND request_sha256=? "
                "AND state IN ('queued','running','cancel_requested')",
                (request_sha256,),
            ).fetchone()
            if existing is not None:
                return self._public(existing, now), False
            cursor = self.conn.execute(
                "INSERT INTO execution_jobs(kind,request_sha256,state,created_at,updated_at) "
                "VALUES ('crawl',?,'queued',?,?)",
                (request_sha256, now, now),
            )
            assert cursor.lastrowid is not None
            return self._public(self._row(cursor.lastrowid), now), True

    @staticmethod
    def _lease(seconds: int) -> None:
        if type(seconds) is not int or not 1 <= seconds <= 300:
            raise _invalid("execution lease must be 1..300 seconds")

    def claim(
        self,
        job_id: int,
        *,
        lease_seconds: int = 30,
        expected_sha256: str | None = None,
        guard: WorkerGuard | None = None,
    ) -> JobClaim:
        self._lease(lease_seconds)
        with self._transaction():
            row = self._row(job_id)
            if expected_sha256 is not None and row["request_sha256"] != expected_sha256:
                raise _invalid("execution request identity mismatch")
            if row["state"] != "queued":
                raise _invalid("execution job is not queued")
            now = self._now()
            token = guard.token if guard is not None else secrets.token_hex(32)
            self.conn.execute(
                "UPDATE execution_jobs SET state='running',updated_at=?,lease_until=?,"
                "owner_sha256=? WHERE id=?",
                (now, now + lease_seconds, hashlib.sha256(token.encode()).hexdigest(), job_id),
            )
            if guard is not None:
                self.conn.execute(
                    "INSERT INTO execution_job_guards"
                    "(job_id,owner_sha256,workspace_identity,guard_identity) VALUES (?,?,?,?)",
                    (job_id, guard.owner_sha256, guard.workspace_identity, guard.guard_identity),
                )
            return JobClaim(job_id, token)

    def _owned(self, claim: JobClaim) -> sqlite3.Row:
        row = self._row(claim.job_id)
        if (
            row["state"] not in ("running", "cancel_requested")
            or not isinstance(claim.token, str)
            or not _SHA.fullmatch(claim.token)
            or not secrets.compare_digest(
                row["owner_sha256"], hashlib.sha256(claim.token.encode()).hexdigest()
            )
        ):
            raise _invalid("execution job ownership mismatch")
        return row

    def attach_run_in_transaction(self, claim: JobClaim, run_id: int) -> None:
        """Attach an actual crawl run within the caller's existing write transaction.

        The caller must own the same workspace Store transaction that inserted the run.
        This method never commits; ownership failure rolls back the enclosing crawl persist.
        """
        if not self.conn.in_transaction:
            raise _invalid("job result link requires an active write transaction")
        if not self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=15").fetchone():
            raise _invalid("job result link requires schema 15")
        self._owned(claim)
        if type(run_id) is not int or not 0 < run_id <= 2**63 - 1:
            raise _invalid("invalid crawl run ID")
        row = self.conn.execute("SELECT kind FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None or row["kind"] != "crawl":
            raise _invalid("job result must link a crawl run")
        if self.conn.execute(
            "SELECT 1 FROM execution_job_runs WHERE job_id=? OR run_id=?", (claim.job_id, run_id)
        ).fetchone():
            raise _invalid("job or crawl run already linked")
        self.conn.execute(
            "INSERT INTO execution_job_runs(job_id,run_id) VALUES (?,?)", (claim.job_id, run_id)
        )

    def record_progress(
        self, claim: JobClaim, phase: str, observed_pages: int, http_requests: int
    ) -> None:
        if (
            phase not in _PHASES
            or type(observed_pages) is not int
            or not 0 <= observed_pages <= 1000
            or type(http_requests) is not int
            or not 0 <= http_requests <= 2**63 - 1
        ):
            raise _invalid("invalid execution checkpoint")
        step = _PHASES.index(phase)
        with self._transaction():
            row = self._owned(claim)
            now = self._now()
            if row["lease_until"] <= now:
                raise _invalid("execution lease expired")
            if not self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=16").fetchone():
                raise _invalid("execution progress requires schema 16")
            previous = self.conn.execute(
                "SELECT * FROM execution_job_progress WHERE job_id=?", (claim.job_id,)
            ).fetchone()
            if previous is not None and (
                step < previous["phase"]
                or observed_pages < previous["observed_pages"]
                or http_requests < previous["http_requests"]
            ):
                raise _invalid("execution checkpoint cannot regress")
            self.conn.execute(
                """INSERT INTO execution_job_progress
                (job_id,phase,observed_pages,http_requests,updated_at)
                VALUES (?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET phase=excluded.phase,
                observed_pages=excluded.observed_pages,http_requests=excluded.http_requests,
                updated_at=excluded.updated_at""",
                (claim.job_id, step, observed_pages, http_requests, now),
            )

    def inspect_recovery(self, job_id: int) -> dict[str, Any]:
        """A snapshot, never authority to release an active identity."""
        with self._transaction(write=False):
            job = self._public(self._row(job_id), self._now())
            active = job["state"] in ("running", "cancel_requested")
            run_id = job.get("result_run_id")
            run = None
            if run_id is not None:
                linked = self.conn.execute(
                    "SELECT id,kind,status,started_at,finished_at FROM runs WHERE id=?", (run_id,)
                ).fetchone()
                if linked is None or linked["kind"] != "crawl":
                    raise _invalid("invalid linked crawl evidence")
                run = dict(linked)
            disposition = (
                "queued_not_claimed"
                if job["state"] == "queued"
                else "terminal"
                if not active
                else "expired_with_committed_run"
                if job["lease_expired"] and run is not None
                else "expired_without_committed_run"
                if job["lease_expired"]
                else "active_lease"
            )
            audit = None
            if self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=17").fetchone():
                saved = self.conn.execute(
                    "SELECT reconciled_at FROM execution_job_guards WHERE job_id=?", (job_id,)
                ).fetchone()
                if saved is not None and saved["reconciled_at"] is not None:
                    audit = {
                        "reconciled_at": saved["reconciled_at"],
                        "outcome": "failed",
                        "evidence": "local_lifetime_guard",
                    }
            return {
                "job": job,
                "linked_run": run,
                "reconciliation": audit,
                "disposition": disposition,
                "worker_stop_confirmed": False,
                "replay_authorized": False,
                "active_identity_held": active or job["state"] == "queued",
            }

    def _recoverable(self, job_id: int, expected_sha256: str) -> tuple[str, str, str]:
        row = self._row(job_id)
        if (
            row["request_sha256"] != expected_sha256
            or row["state"] not in ("running", "cancel_requested")
            or row["lease_until"] > self._now()
        ):
            raise _invalid("recovery requires exact expired active job identity")
        if not self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=17").fetchone():
            raise _invalid("recovery requires schema 17")
        binding = self.conn.execute(
            "SELECT * FROM execution_job_guards WHERE job_id=?", (job_id,)
        ).fetchone()
        if (
            binding is None
            or binding["owner_sha256"] != row["owner_sha256"]
            or binding["reconciled_at"] is not None
        ):
            raise _invalid("job lacks exact worker lifetime guard")
        return (
            str(binding["owner_sha256"]),
            str(binding["workspace_identity"]),
            str(binding["guard_identity"]),
        )

    def reconcile_failed(self, job_id: int, expected_sha256: str) -> dict[str, Any]:
        """Explicit local-only resolution; no success assertion or automatic replay."""
        with self._transaction(write=False):
            binding = self._recoverable(job_id, expected_sha256)
            db = Path(self.conn.execute("PRAGMA database_list").fetchone()[2])
        with released_worker_guard(db, job_id, *binding), self._transaction():
            if self._recoverable(job_id, expected_sha256) != binding:
                raise _invalid("worker identity changed during recovery")
            now = self._now()
            self.conn.execute(
                "UPDATE execution_jobs SET state='failed',updated_at=?,finished_at=?,"
                "lease_until=NULL,owner_sha256=NULL WHERE id=?",
                (now, now, job_id),
            )
            self.conn.execute(
                "UPDATE execution_job_guards SET reconciled_at=? WHERE job_id=?", (now, job_id)
            )
            return {
                "job": self._public(self._row(job_id), now),
                "reconciled_at": now,
                "guard_released": True,
                "replay_started": False,
            }

    def archive_terminal_guard(self, job_id: int, expected_sha256: str) -> dict[str, Any]:
        """Retain an exact terminal guard outside the active directory, never delete it."""
        with self._transaction():
            row = self._row(job_id)
            if row["request_sha256"] != expected_sha256 or row["state"] not in (
                "succeeded",
                "failed",
                "cancelled",
            ):
                raise _invalid("guard archive requires exact terminal job identity")
            if not self.conn.execute("SELECT 1 FROM schema_migrations WHERE version=17").fetchone():
                raise _invalid("guard archive requires schema 17")
            binding = self.conn.execute(
                "SELECT * FROM execution_job_guards WHERE job_id=?", (job_id,)
            ).fetchone()
            if binding is None:
                raise _invalid("job lacks exact worker lifetime guard")
            db = Path(self.conn.execute("PRAGMA database_list").fetchone()[2])
            already = archive_released_guard(
                db,
                job_id,
                binding["owner_sha256"],
                binding["workspace_identity"],
                binding["guard_identity"],
            )
            return {
                "job": self._public(row, self._now()),
                "guard_archived": True,
                "already_archived": already,
                "guard_deleted": False,
                "replay_started": False,
            }

    def heartbeat(self, claim: JobClaim, *, lease_seconds: int = 30) -> dict[str, Any]:
        self._lease(lease_seconds)
        with self._transaction():
            row = self._owned(claim)
            now = self._now()
            if row["lease_until"] <= now:
                raise _invalid("execution lease expired; no automatic takeover")
            self.conn.execute(
                "UPDATE execution_jobs SET updated_at=?,lease_until=? WHERE id=?",
                (now, now + lease_seconds, claim.job_id),
            )
            return self._public(self._row(claim.job_id), now)

    def cancel(self, job_id: int) -> dict[str, Any]:
        with self._transaction():
            row = self._row(job_id)
            now = self._now()
            if row["state"] == "queued":
                self.conn.execute(
                    "UPDATE execution_jobs SET state='cancelled',updated_at=?,"
                    "cancel_requested_at=?,finished_at=? WHERE id=?",
                    (now, now, now, job_id),
                )
            elif row["state"] == "running":
                self.conn.execute(
                    "UPDATE execution_jobs SET state='cancel_requested',updated_at=?,"
                    "cancel_requested_at=? WHERE id=?",
                    (now, now, job_id),
                )
            return self._public(self._row(job_id), now)

    def cancel_owned(self, claim: JobClaim) -> None:
        """Request stop only for a verified owner (server shutdown)."""
        with self._transaction():
            row = self._owned(claim)
            if row["state"] == "running":
                now = self._now()
                self.conn.execute(
                    "UPDATE execution_jobs SET state='cancel_requested',updated_at=?,"
                    "cancel_requested_at=? WHERE id=?",
                    (now, now, claim.job_id),
                )

    def finish(self, claim: JobClaim, *, outcome: str) -> dict[str, Any]:
        if outcome not in ("succeeded", "failed", "cancelled"):
            raise _invalid("invalid execution outcome")
        with self._transaction():
            row = self._owned(claim)
            if outcome == "cancelled" and row["state"] != "cancel_requested":
                raise _invalid("cancelled outcome requires an explicit stop request")
            now = self._now()
            self.conn.execute(
                "UPDATE execution_jobs SET state=?,updated_at=?,finished_at=?,"
                "lease_until=NULL,owner_sha256=NULL WHERE id=?",
                (outcome, now, now, claim.job_id),
            )
            return self._public(self._row(claim.job_id), now)
