"""Offline durable write reconciliation: no provider calls."""

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.store import Store
from lv24_seo.store.db import migrate

ACTION = "indexnow"
TARGET = "example.com"
KEY = "job-1"
DIGEST = "a" * 64


def _claim(store: Store) -> dict:
    assert store.claim_provider_write(ACTION, TARGET, KEY, DIGEST) == "claimed"
    assert store.mark_provider_write_unknown(ACTION, TARGET, KEY, DIGEST)
    return store.list_provider_writes()[0]


def _resolve(store: Store, claim: dict, **kwargs: object) -> int:
    args = {
        "expected_claimed_at": claim["sent_at"],
        "expected_status": claim["status"],
        "resolution": "confirmed_not_applied",
        "evidence_ref": "local-audit-123",
        "workers_stopped": True,
        **kwargs,
    }
    return store.reconcile_provider_write(ACTION, TARGET, KEY, DIGEST, **args)


def test_verified_non_execution_allows_bound_retry_and_audits(tmp_path: Path) -> None:
    path = tmp_path / "write.db"
    with Store(path) as store:
        claim = _claim(store)
        with pytest.raises(ValueError, match="stop all"):
            _resolve(store, claim, workers_stopped=False)
        with pytest.raises(ValueError, match="evidence reference"):
            _resolve(store, claim, evidence_ref="")
        with pytest.raises(ValueError, match="changed"):
            _resolve(store, claim, expected_claimed_at="stale")
        assert store.list_write_reconciliations() == []
        assert _resolve(store, claim) == 1
        assert store.list_provider_writes() == []
        assert store.list_provider_writes(unresolved_only=False)[0]["status"] == "failed_safe"
    with Store(path) as store:
        audit = store.list_write_reconciliations()[0]
        assert audit["resolution"] == "confirmed_not_applied"
        assert audit["claimed_at"] == claim["sent_at"]
        assert audit["evidence_ref"] == "local-audit-123"
        assert store.claim_provider_write(ACTION, TARGET, KEY, "other") == "conflict"
        assert store.claim_provider_write(ACTION, TARGET, KEY, DIGEST) == "claimed"
        assert store.mark_provider_write_unknown(ACTION, TARGET, KEY, DIGEST)
        with pytest.raises(ValueError, match="changed"):
            _resolve(store, claim)
        assert len(store.list_write_reconciliations()) == 1


def test_confirmed_applied_blocks_replay_but_unblocks_new_keys(tmp_path: Path) -> None:
    with Store(tmp_path / "write.db") as store:
        claim = _claim(store)
        assert _resolve(store, claim, resolution="confirmed_applied") == 1
        assert store.claim_provider_write(ACTION, TARGET, KEY, DIGEST) == "sent"
        assert store.claim_provider_write(ACTION, TARGET, "new-job", "other") == "claimed"


def test_migrate_v6_preserves_legacy_pending_and_delivery(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with Store(path) as store:
        store.record_send(ACTION, TARGET, KEY, DIGEST, "write", status="pending")
        store.record_send("weekly", TARGET, "week", DIGEST, "email", status="pending")
        store.conn.execute("DROP TABLE write_reconciliations")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 7")
        store.conn.commit()
    with Store(path) as store:
        assert migrate(store.conn) == []
        claim = store.list_provider_writes()[0]
        assert claim["status"] == "pending"
        assert store.claim_provider_write(ACTION, TARGET, "other", "other") == "unknown_outcome"
        assert not store.release_send(ACTION, TARGET, KEY, DIGEST, "write")
        assert store.release_send("weekly", TARGET, "week", DIGEST, "email")
        assert _resolve(store, claim, resolution="confirmed_applied") == 1


def test_cli_attestation_requires_explicit_confirmation(tmp_path: Path) -> None:
    config = tmp_path / "seo.toml"
    config.write_text(
        '[project]\nname = "Example"\n[storage]\ndata_dir = "./data"\n', encoding="utf-8"
    )
    (tmp_path / "data").mkdir()
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        claim = _claim(store)
    runner = CliRunner()
    listed = runner.invoke(app, ["indexing", "write-ledger", "--config", str(config), "--json"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["data"]["claims"] == [claim]
    args = [
        "indexing",
        "reconcile-write",
        "--action",
        ACTION,
        "--target",
        TARGET,
        "--key",
        KEY,
        "--digest",
        DIGEST,
        "--claimed-at",
        claim["sent_at"],
        "--status",
        claim["status"],
        "--resolution",
        "confirmed_not_applied",
        "--evidence-ref",
        "local-audit-123",
        "--config",
        str(config),
        "--json",
    ]
    denied = runner.invoke(app, args)
    assert denied.exit_code == 2
    assert json.loads(denied.output)["error"]["code"] == "WRITE_DISABLED"
    accepted = runner.invoke(app, [*args, "--allow-write", "--confirm-workers-stopped"])
    assert accepted.exit_code == 0, accepted.output
    assert json.loads(accepted.output)["data"]["provider_verified"] is False
    stale = runner.invoke(app, [*args, "--allow-write", "--confirm-workers-stopped"])
    assert stale.exit_code == 2
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        assert len(store.list_write_reconciliations()) == 1


def test_audit_insert_failure_rolls_back_claim_resolution(tmp_path: Path) -> None:
    with Store(tmp_path / "write.db") as store:
        claim = _claim(store)
        store.conn.execute(
            """CREATE TRIGGER fail_audit BEFORE INSERT ON write_reconciliations
               BEGIN SELECT RAISE(ABORT, 'injected failure'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            _resolve(store, claim)
        assert store.list_provider_writes() == [claim]
        assert store.list_write_reconciliations() == []
        assert store.claim_provider_write(ACTION, TARGET, "new-job", "other") == "unknown_outcome"


def test_memory_ledger_cannot_claim_provider_writes() -> None:
    with Store(":memory:") as store, pytest.raises(ValueError, match="file-backed"):
        store.claim_provider_write(ACTION, TARGET, KEY, DIGEST)
