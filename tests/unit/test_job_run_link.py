"""Atomic persistent job result links."""

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.db import migrate
from lv24_seo.store.job_ledger import JobClaim, JobLedger


def test_link_survives_reopen_before_terminal_receipt(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue("a" * 64)
        claim = ledger.claim(job["id"])
        with store.atomic():
            run = store.record_run("crawl", "synthetic", "ok")
            ledger.attach_run_in_transaction(claim, run)
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        held, created = ledger.enqueue("a" * 64)
        assert not created and held["state"] == "running"
        assert held["result_run_id"] == run
        assert ledger.list_jobs()["jobs"][0]["result_run_id"] == run
        assert ledger.finish(claim, outcome="succeeded")["result_run_id"] == run


def test_atomic_rollback_and_ownership(tmp_path):
    with Store(tmp_path / "seo.sqlite3") as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue("a" * 64)
        claim = ledger.claim(job["id"])
        with pytest.raises(SeoError, match="active write"):
            ledger.attach_run_in_transaction(claim, 1)
        with pytest.raises(SeoError, match="ownership"), store.atomic():
            run = store.record_run("crawl", "synthetic", "ok")
            ledger.attach_run_in_transaction(JobClaim(job["id"], "b" * 64), run)
        with pytest.raises(RuntimeError, match="synthetic"), store.atomic():
            run = store.record_run("crawl", "synthetic", "ok")
            ledger.attach_run_in_transaction(claim, run)
            raise RuntimeError("synthetic rollback")
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
        assert ledger.status(job["id"])["result_run_id"] is None
        with pytest.raises(SeoError, match="crawl run"), store.atomic():
            run = store.record_run("sync", "synthetic", "ok")
            ledger.attach_run_in_transaction(claim, run)
        with store.atomic():
            run = store.record_run("crawl", "synthetic", "ok")
            ledger.attach_run_in_transaction(claim, run)
        with pytest.raises(SeoError, match="already linked"), store.atomic():
            other = store.record_run("crawl", "synthetic", "ok")
            ledger.attach_run_in_transaction(claim, other)
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


def test_schema14_status_then_additive_schema15(tmp_path):
    with Store(tmp_path / "seo.sqlite3") as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue("a" * 64)
        store.conn.execute("DROP TABLE execution_job_guards")
        store.conn.execute("DROP TABLE execution_job_progress")
        store.conn.execute("DROP TABLE execution_job_runs")
        store.conn.execute("DELETE FROM schema_migrations WHERE version>=15")
        store.conn.commit()
        before = ledger.status(job["id"])
        assert "result_run_id" not in before
        assert migrate(store.conn) == [15, 16, 17]
        assert ledger.status(job["id"]) == {**before, "result_run_id": None, "progress": None}
        assert migrate(store.conn) == []
