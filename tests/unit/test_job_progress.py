import json

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.db import migrate
from lv24_seo.store.job_ledger import JobClaim, JobLedger


def test_checkpoint_monotonic_owner_bound_and_durable(tmp_path):
    db = tmp_path / "seo.sqlite3"
    now = [100.0]
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: now[0])
        job, _ = ledger.enqueue("a" * 64)
        jid = job["id"]
        assert job["progress"] is None
        claim = ledger.claim(jid, lease_seconds=10)
        ledger.record_progress(claim, "acquiring", 1, 3)
        now[0] = 101
        ledger.record_progress(claim, "analyzing", 2, 4)
        for args in [
            ("acquiring", 2, 4),
            ("analyzing", 1, 4),
            ("analyzing", 2, 3),
            ("persisting", 1001, 4),
        ]:
            with pytest.raises(SeoError):
                ledger.record_progress(claim, *args)
        with pytest.raises(SeoError):
            ledger.record_progress(JobClaim(jid, "b" * 64), "persisting", 2, 4)
    now[0] = 111
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: now[0])
        inspected = ledger.inspect_recovery(jid)
        assert inspected["disposition"] == "expired_without_committed_run"
        assert inspected["active_identity_held"] and not inspected["replay_authorized"]
        assert not inspected["worker_stop_confirmed"]
        assert inspected["job"]["progress"] == {
            "phase": "analyzing",
            "observed_pages": 2,
            "http_requests": 4,
            "updated_at": 101,
        }
        with pytest.raises(SeoError, match="expired"):
            ledger.record_progress(claim, "persisting", 2, 4)
        assert not ledger.enqueue("a" * 64)[1]


def test_recovery_linked_run_and_read_only_cli(tmp_path):
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n', encoding="utf-8"
    )
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue("c" * 64)
        jid = job["id"]
        assert ledger.inspect_recovery(jid)["disposition"] == "queued_not_claimed"
        claim = ledger.claim(jid, lease_seconds=1)
        assert ledger.inspect_recovery(jid)["disposition"] == "active_lease"
        with store.atomic():
            run = store.record_run("crawl", "synthetic", "partial")
            ledger.attach_run_in_transaction(claim, run)
    before = db.read_bytes()
    res = CliRunner().invoke(
        app, ["job", "recover-inspect", str(jid), "--config", str(cfg), "--json"]
    )
    assert res.exit_code == 0, res.output
    inspected = json.loads(res.stdout)["data"]
    assert inspected["disposition"] == "expired_with_committed_run"
    assert inspected["linked_run"]["id"] == run
    assert inspected["linked_run"]["status"] == "partial"
    assert not inspected["worker_stop_confirmed"] and not inspected["replay_authorized"]
    assert db.read_bytes() == before
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        assert not ledger.enqueue("c" * 64)[1]
        ledger.finish(claim, outcome="succeeded")
        inspected = ledger.inspect_recovery(jid)
        assert inspected["disposition"] == "terminal" and not inspected["active_identity_held"]


def test_schema15_read_then_schema16_upgrade(tmp_path):
    with Store(tmp_path / "seo.sqlite3") as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue("d" * 64)
        store.conn.execute("DROP TABLE execution_job_guards")
        store.conn.execute("DROP TABLE execution_job_progress")
        store.conn.execute("DELETE FROM schema_migrations WHERE version>=16")
        store.conn.commit()
        before = ledger.status(job["id"])
        assert "progress" not in before
        assert migrate(store.conn) == [16, 17]
        assert ledger.status(job["id"]) == {**before, "progress": None}
        assert migrate(store.conn) == []
