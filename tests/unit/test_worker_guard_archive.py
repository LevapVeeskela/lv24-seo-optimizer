"""Retirement of exact terminal guards without deleting recovery evidence."""

import json
import shutil

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobLedger
from lv24_seo.store.worker_guard import file_identity, new_worker_guard

SHA = "a" * 64


def test_archive_requires_terminal_released_exact_identity(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            claim = ledger.claim(jid, guard=guard)
            path = tmp_path / ".seo.sqlite3.execution-guards" / (guard.owner_sha256 + ".sqlite3")
            with pytest.raises(SeoError, match="terminal"):
                ledger.archive_terminal_guard(jid, SHA)
            ledger.finish(claim, outcome="succeeded")
            with pytest.raises(SeoError, match="guard"):
                ledger.archive_terminal_guard(jid, SHA)
            assert path.is_file()
        before = path.read_bytes()
        original_identity = file_identity(path)
        with pytest.raises(SeoError, match="identity"):
            ledger.archive_terminal_guard(jid, "b" * 64)
        result = ledger.archive_terminal_guard(jid, SHA)
        archived = path.parent / "retired" / path.name
        assert result["guard_archived"] and not result["already_archived"]
        assert not result["guard_deleted"] and not result["replay_started"]
        assert not path.exists() and archived.read_bytes() == before
        assert file_identity(archived) == original_identity
        assert ledger.archive_terminal_guard(jid, SHA)["already_archived"]
        assert ledger.status(jid)["state"] == "succeeded"
        assert store.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_reconciled_guard_archive_preserves_audit_and_ignores_unbound(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn, clock=lambda: 100.0)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            ledger.claim(jid, lease_seconds=1, guard=guard)
            path = tmp_path / ".seo.sqlite3.execution-guards" / (guard.owner_sha256 + ".sqlite3")
        with new_worker_guard(db, jid) as unbound:
            orphan = path.with_name(unbound.owner_sha256 + ".sqlite3")
        later = JobLedger(store.conn, clock=lambda: 200.0)
        later.reconcile_failed(jid, SHA)
        before = later.inspect_recovery(jid)
        later.archive_terminal_guard(jid, SHA)
        assert later.inspect_recovery(jid) == before
        assert orphan.is_file()
        with pytest.raises(SeoError):
            later.reconcile_failed(jid, SHA)


def test_replacement_and_duplicate_guard_refused(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            claim = ledger.claim(jid, guard=guard)
            ledger.finish(claim, outcome="failed")
            path = tmp_path / ".seo.sqlite3.execution-guards" / (guard.owner_sha256 + ".sqlite3")
        original = path.with_suffix(".original")
        path.rename(original)
        shutil.copyfile(original, path)
        with pytest.raises(SeoError, match="guard"):
            ledger.archive_terminal_guard(jid, SHA)
        assert path.exists() and original.exists()
        path.unlink()
        original.rename(path)
        retired = path.parent / "retired"
        retired.mkdir(exist_ok=True)
        duplicate = retired / path.name
        shutil.copyfile(path, duplicate)
        with pytest.raises(SeoError, match="guard"):
            ledger.archive_terminal_guard(jid, SHA)
        assert path.exists() and duplicate.exists()


def test_cli_archive_requires_offline_confirmation(tmp_path):
    db = tmp_path / "seo.sqlite3"
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n', encoding="utf-8"
    )
    with Store(db) as store:
        ledger = JobLedger(store.conn)
        job, _ = ledger.enqueue(SHA)
        jid = job["id"]
        with new_worker_guard(db, jid) as guard:
            ledger.finish(ledger.claim(jid, guard=guard), outcome="failed")
    cmd = [
        "job",
        "guard-archive",
        str(jid),
        "--request-sha256",
        SHA,
        "--config",
        str(cfg),
        "--json",
    ]
    runner = CliRunner()
    refused = runner.invoke(app, cmd)
    assert refused.exit_code == 2
    assert json.loads(refused.stdout)["error"]["code"] == "WRITE_DISABLED"
    result = runner.invoke(app, [*cmd, "--confirm-local-offline"])
    assert result.exit_code == 0, result.output
    receipt = json.loads(result.stdout)
    assert receipt["data"]["guard_archived"] and not receipt["data"]["guard_deleted"]
