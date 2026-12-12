"""Job ledger concurrency, restart, cancellation and migration regressions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.db import migrate
from lv24_seo.store.job_ledger import JobClaim, JobLedger

SHA = "a" * 64


def test_job_lifecycle_and_expired_lease_never_reclaims(tmp_path):
    db = tmp_path / "seo.sqlite3"
    now = [100.0]
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: now[0])
        job, created = ledger.enqueue(SHA)
        assert created and job["state"] == "queued"
        job_id = job["id"]
        claim = ledger.claim(job_id, lease_seconds=5)
        assert claim.token not in repr(ledger.status(job_id))
        assert "owner_sha256" not in ledger.status(job_id)
        now[0] = 103
        assert ledger.heartbeat(claim, lease_seconds=5)["lease_until"] == 108
    now[0] = 109
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: now[0])
        job, created = ledger.enqueue(SHA)
        assert not created and job["id"] == job_id and job["lease_expired"]
        with pytest.raises(SeoError, match="not queued"):
            ledger.claim(job_id)
        with pytest.raises(SeoError, match="expired"):
            ledger.heartbeat(claim)
        assert ledger.cancel(job_id)["state"] == "cancel_requested"
        assert ledger.cancel(job_id)["cancel_requested_at"] == 109
        with pytest.raises(SeoError, match="ownership"):
            ledger.finish(JobClaim(job_id, "b" * 64), outcome="cancelled")
        now[0] = 110
        assert ledger.finish(claim, outcome="cancelled")["state"] == "cancelled"
        next_job, created = ledger.enqueue(SHA)
        assert created and next_job["id"] != job_id
        assert ledger.cancel(next_job["id"])["state"] == "cancelled"


def test_cancel_request_is_not_a_terminal_outcome(tmp_path):
    with Store(tmp_path / "seo.sqlite3") as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue(SHA)
        claim = ledger.claim(job["id"])
        with pytest.raises(SeoError, match="explicit stop"):
            ledger.finish(claim, outcome="cancelled")
        ledger.cancel(job["id"])
        result = ledger.finish(claim, outcome="succeeded")
        assert result["state"] == "succeeded" and result["cancel_requested_at"] is not None
        assert ledger.cancel(job["id"]) == result
        with pytest.raises(SeoError, match="ownership"):
            ledger.finish(claim, outcome="failed")


def test_parallel_connections_enqueue_and_claim_once(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db):
        pass
    barrier = Barrier(4)

    def compete():
        with Store(db) as store:
            ledger = JobLedger(store.conn)
            barrier.wait(timeout=15)
            job, created = ledger.enqueue(SHA)
            try:
                claim = ledger.claim(job["id"])
            except SeoError:
                claim = None
            return job["id"], created, claim

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: compete(), range(4)))
    assert len({r[0] for r in results}) == 1
    assert sum(r[1] for r in results) == 1
    claims = [r[2] for r in results if r[2] is not None]
    assert len(claims) == 1
    with Store(db) as store:
        assert JobLedger(store.conn).finish(claims[0], outcome="succeeded")["state"] == "succeeded"


def test_schema14_migration_preserves_history(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        conn = store.conn
        conn.execute("DROP TABLE execution_job_guards")
        conn.execute("DROP TABLE execution_job_progress")
        conn.execute("DROP TABLE execution_job_runs")
        conn.execute("DROP TABLE execution_jobs")
        conn.execute("DELETE FROM schema_migrations WHERE version>=14")
        conn.commit()
        before = [tuple(r) for r in conn.execute("SELECT * FROM schema_migrations")]
        with pytest.raises(SeoError, match="schema 14"):
            JobLedger(conn).enqueue(SHA)
        assert migrate(conn) == [14, 15, 16, 17]
        assert migrate(conn) == []
        after = [tuple(r) for r in conn.execute("SELECT * FROM schema_migrations WHERE version<14")]
        assert before == after
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("digest", ["", "A" * 64, "f" * 63, None, True])
def test_invalid_identity_refused(tmp_path, digest):
    with Store(tmp_path / "seo.sqlite3") as store:
        ledger = JobLedger(store.conn)
        with pytest.raises(SeoError):
            ledger.enqueue(digest)
        assert store.conn.execute("SELECT count(*) FROM execution_jobs").fetchone()[0] == 0


def test_refuses_nested_transaction(tmp_path):
    with Store(tmp_path / "seo.sqlite3") as store:
        store.conn.execute("BEGIN")
        with pytest.raises(SeoError, match="independent"):
            JobLedger(store.conn).enqueue(SHA)
        assert store.conn.in_transaction
        store.conn.rollback()


def test_abrupt_worker_exit_keeps_active_identity_held(tmp_path):
    import subprocess
    import sys

    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(SHA)
    script = """
import os, sys
from pathlib import Path
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
with Store(Path(sys.argv[1])) as store:
    JobLedger(store.conn, clock=lambda: 100.0).claim(int(sys.argv[2]), lease_seconds=1)
    os._exit(73)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(db), str(job["id"])],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 73, result.stderr
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 200.0)
        held, created = ledger.enqueue(SHA)
        assert not created and held["id"] == job["id"] and held["lease_expired"]
        assert ledger.cancel(job["id"])["state"] == "cancel_requested"
        with pytest.raises(SeoError, match="not queued"):
            ledger.claim(job["id"])
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
