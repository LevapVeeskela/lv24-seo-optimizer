"""Local lifetime guard: process loss, live-owner refusal, exact identity."""

import subprocess
import sys

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
from lv24_seo.store.worker_guard import new_worker_guard

SHA = "a" * 64


def test_live_guard_and_wrong_identity_refused(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            claim = ledger.claim(jid, lease_seconds=1, guard=guard)
            other = JobLedger(store.conn, clock=lambda: 200.0)
            with pytest.raises(SeoError, match="exact expired"):
                other.reconcile_failed(jid, "b" * 64)
            with pytest.raises(SeoError, match="guard"):
                other.reconcile_failed(jid, SHA)
            assert other.status(jid)["state"] == "running"
        result = other.reconcile_failed(jid, SHA)
        assert result["job"]["state"] == "failed"
        assert result["guard_released"] and not result["replay_started"]
        assert (
            store.conn.execute("SELECT reconciled_at FROM execution_job_guards").fetchone()[0]
            == 200
        )
        with pytest.raises(SeoError):
            other.finish(claim, outcome="succeeded")
        assert other.enqueue(SHA)[1]


def test_abrupt_exit_releases_exact_guard(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(SHA)
    script = """
import os, sys
from pathlib import Path
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
from lv24_seo.store.worker_guard import new_worker_guard
db=Path(sys.argv[1])
jid=int(sys.argv[2])
with new_worker_guard(db,jid) as guard, Store(db) as store:
    JobLedger(store.conn,clock=lambda:100.).claim(jid,lease_seconds=1,guard=guard)
    os._exit(73)
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(db), str(job["id"])],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 73, proc.stderr
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 200.0)
        assert ledger.reconcile_failed(job["id"], SHA)["job"]["state"] == "failed"
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_legacy_and_missing_guard_fail_closed(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        a, _ = ledger.enqueue(SHA)
        ledger.claim(a["id"], lease_seconds=1)
        b, _ = ledger.enqueue("b" * 64)
        with new_worker_guard(db, b["id"]) as guard:
            ledger.claim(b["id"], lease_seconds=1, guard=guard)
        p = next((tmp_path / ".seo.sqlite3.execution-guards").glob("*.sqlite3"))
        p.unlink()
        later = JobLedger(store.conn, clock=lambda: 200.0)
        for job in (a, b):
            with pytest.raises(SeoError, match="guard"):
                later.reconcile_failed(job["id"], job["request_sha256"])
            assert later.status(job["id"])["state"] == "running"


def test_live_subprocess_guard_cli_and_concurrent_recovery(tmp_path):
    import json
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from typer.testing import CliRunner

    from lv24_seo.cli.main import app

    db = tmp_path / "seo.sqlite3"
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n', encoding="utf-8"
    )
    with Store(db) as store:
        job, _ = JobLedger(store.conn).enqueue(SHA)
    script = """
import os, sys
from pathlib import Path
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
from lv24_seo.store.worker_guard import new_worker_guard
db=Path(sys.argv[1])
jid=int(sys.argv[2])
with new_worker_guard(db,jid) as guard, Store(db) as store:
    JobLedger(store.conn,clock=lambda:100.).claim(jid,lease_seconds=1,guard=guard)
    Path(sys.argv[3]).write_text("claimed")
    sys.stdin.readline()
    os._exit(73)
"""
    marker = tmp_path / "claimed"
    args = [sys.executable, "-c", script, str(db), str(job["id"]), str(marker)]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as proc:
        try:
            deadline = time.monotonic() + 20
            while not marker.exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            runner = CliRunner()
            cmd = [
                "job",
                "recover-failed",
                str(job["id"]),
                "--request-sha256",
                SHA,
                "--config",
                str(cfg),
                "--json",
            ]
            before = runner.invoke(app, cmd)
            assert before.exit_code == 2
            assert json.loads(before.stdout)["error"]["code"] == "WRITE_DISABLED"
            blocked = runner.invoke(app, [*cmd, "--confirm-local-interrupted"])
            assert blocked.exit_code == 2
            assert "guard" in json.loads(blocked.stdout)["error"]["message"]
            with Store(db) as store:
                assert JobLedger(store.conn).status(job["id"])["state"] == "running"
            _, err = proc.communicate(input="exit\n", timeout=20)
            assert proc.returncode == 73, err
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
    barrier = Barrier(8)

    def recover():
        with Store(db) as store:
            ledger = JobLedger(store.conn)
            barrier.wait(timeout=20)
            try:
                return ledger.reconcile_failed(job["id"], SHA)["job"]["state"]
            except SeoError:
                return "refused"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: recover(), range(8)))
    assert outcomes.count("failed") == 1 and outcomes.count("refused") == 7
    with Store(db) as store:
        assert JobLedger(store.conn).status(job["id"])["state"] == "failed"
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_guard_copy_cannot_replace_bound_file(tmp_path):
    import shutil

    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue(SHA)
        with new_worker_guard(db, job["id"]) as guard:
            ledger.claim(job["id"], lease_seconds=1, guard=guard)
        path = next((tmp_path / ".seo.sqlite3.execution-guards").glob("*.sqlite3"))
        other = path.with_suffix(".replacement")
        shutil.copyfile(path, other)
        path.replace(path.with_suffix(".original"))
        other.replace(path)
        later = JobLedger(store.conn, clock=lambda: 200.0)
        with pytest.raises(SeoError, match="guard"):
            later.reconcile_failed(job["id"], SHA)
        assert later.status(job["id"])["state"] == "running"


def test_recover_failed_cli_preserves_linked_run_and_audit(tmp_path):
    import json

    from typer.testing import CliRunner

    from lv24_seo.cli.main import app

    db = tmp_path / "seo.sqlite3"
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n',
        encoding="utf-8",
    )
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            claim = ledger.claim(jid, lease_seconds=1, guard=guard)
            with store.atomic():
                run = store.record_run("crawl", "synthetic", "partial")
                ledger.attach_run_in_transaction(claim, run)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "job",
            "recover-failed",
            str(jid),
            "--request-sha256",
            SHA,
            "--confirm-local-interrupted",
            "--config",
            str(cfg),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.stdout)["data"]
    assert receipt["job"]["state"] == "failed" and receipt["job"]["result_run_id"] == run
    assert not receipt["replay_started"] and receipt["guard_released"]
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        inspected = ledger.inspect_recovery(jid)
        assert inspected["linked_run"]["status"] == "partial"
        assert inspected["reconciliation"] == {
            "reconciled_at": receipt["reconciled_at"],
            "outcome": "failed",
            "evidence": "local_lifetime_guard",
        }
        assert not inspected["replay_authorized"]
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
