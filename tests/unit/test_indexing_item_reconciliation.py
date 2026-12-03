"""Operator item attestations preserve original evidence and keep parent hold."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.store import Store
from lv24_seo.store.db import migrate

TARGET = "https:example.com:443"
URLS = ["https://example.com/a", "https://example.com/b", "https://example.com/c"]
DIGEST = "digest"
KEY = "job"


def _prepare(store: Store) -> int:
    assert (
        store.claim_provider_write("recrawl", TARGET, KEY, DIGEST, attempt_urls=URLS) == "claimed"
    )
    attempt = store.active_indexing_attempt("recrawl", TARGET, KEY, DIGEST)
    store.begin_indexing_dispatch(attempt, 0, URLS[0])
    store.finish_indexing_dispatch(attempt, 0, URLS[0], "accepted", task_id="receipt")
    store.begin_indexing_dispatch(attempt, 1, URLS[1])
    return attempt


def _attest(store: Store, attempt: int, ordinal: int = 1, **overrides: object) -> int:
    parent = store.get_indexing_attempt(attempt)
    assert parent is not None
    item = store.list_indexing_attempt_items(attempt)[ordinal]
    kwargs = {
        "expected_claimed_at": parent["claimed_at"],
        "expected_status": item["status"],
        "expected_started_at": item["started_at"],
        "expected_finished_at": item["finished_at"],
        "resolution": "confirmed_not_applied",
        "evidence_ref": "verified-local-provider-audit",
        "workers_stopped": True,
        **overrides,
    }
    return store.reconcile_indexing_item(attempt, ordinal, URLS[ordinal], **kwargs)


def test_attestation_fences_worker_and_preserves_history(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    with Store(path) as store:
        attempt = _prepare(store)
        with pytest.raises(ValueError, match="stop all"):
            _attest(store, attempt, workers_stopped=False)
        with pytest.raises(ValueError, match="changed"):
            _attest(store, attempt, expected_started_at="stale")
        with pytest.raises(ValueError, match="no dispatch"):
            _attest(store, attempt, 2, resolution="confirmed_applied")
        assert store.list_provider_writes()[0]["status"] == "pending"
        assert _attest(store, attempt) == 1
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
        with pytest.raises(ValueError, match="no longer owns"):
            store.begin_indexing_dispatch(attempt, 2, URLS[2])
        with pytest.raises(ValueError, match="already"):
            _attest(store, attempt)
    with Store(path) as store:
        items = store.list_indexing_attempt_items(attempt)
        assert [item["status"] for item in items] == ["accepted", "dispatching", "planned"]
        assert items[0]["task_id"] == "receipt"
        assert items[1]["operator_resolution"] == "confirmed_not_applied"
        assert store.indexing_recovery_summary(attempt) == {
            "counts": {"do_not_replay": 1, "attested_no_effect": 1, "no_dispatch_intent": 1},
            "dispatch_authorized": False,
        }
        assert (
            store.claim_provider_write("recrawl", TARGET, "force", "different") == "unknown_outcome"
        )
        claim = store.list_provider_writes()[0]
        with pytest.raises(ValueError, match="item reconciliation exists"):
            store.reconcile_provider_write(
                "recrawl",
                TARGET,
                KEY,
                DIGEST,
                expected_claimed_at=claim["sent_at"],
                expected_status=claim["status"],
                resolution="confirmed_applied",
                evidence_ref="audit",
                workers_stopped=True,
            )


def test_audit_failure_rolls_back_worker_fence(tmp_path: Path) -> None:
    with Store(tmp_path / "ledger.db") as store:
        attempt = _prepare(store)
        store.conn.execute(
            """CREATE TRIGGER injected BEFORE INSERT ON indexing_item_reconciliations
            BEGIN SELECT RAISE(ABORT, 'injected'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            _attest(store, attempt)
        assert store.list_provider_writes()[0]["status"] == "pending"
        assert store.list_indexing_attempt_items(attempt)[1]["operator_resolution"] is None


def test_only_one_concurrent_attestation(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    with Store(path) as store:
        attempt = _prepare(store)

    def record(_: int) -> bool:
        with Store(path) as store:
            try:
                _attest(store, attempt)
            except ValueError:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(record, range(2))) == [False, True]


def test_migration_v8_preserves_attempt_and_claim(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with Store(path) as store:
        attempt = _prepare(store)
        store.conn.execute("DROP TABLE indexing_recovery_handoffs")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 11")
        store.conn.execute("DROP TABLE indexing_recovery_settlements")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 10")
        store.conn.execute("DROP TABLE indexing_item_reconciliations")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 9")
        store.conn.commit()
    with Store(path) as store:
        assert migrate(store.conn) == []
        assert store.list_indexing_attempt_items(attempt)[1]["status"] == "dispatching"
        assert store.indexing_recovery_summary(attempt)["counts"]["unresolved"] == 1
        assert _attest(store, attempt) == 1


def test_cli_requires_confirmation_and_reports_local_evidence(tmp_path: Path) -> None:
    config = tmp_path / "seo.toml"
    config.write_text(
        '[project]\nname = "Example"\n[storage]\ndata_dir = "./data"\n', encoding="utf-8"
    )
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        attempt = _prepare(store)
        parent = store.get_indexing_attempt(attempt)
        assert parent is not None
        item = store.list_indexing_attempt_items(attempt)[1]
    args = [
        "indexing",
        "reconcile-item",
        "--attempt-id",
        str(attempt),
        "--ordinal",
        "1",
        "--url",
        URLS[1],
        "--claimed-at",
        parent["claimed_at"],
        "--status",
        "dispatching",
        "--started-at",
        item["started_at"],
        "--resolution",
        "confirmed_not_applied",
        "--evidence-ref",
        "local-audit",
        "--config",
        str(config),
        "--json",
    ]
    runner = CliRunner()
    denied = runner.invoke(app, args)
    assert denied.exit_code == 2, denied.output
    result = runner.invoke(app, [*args, "--allow-write", "--confirm-workers-stopped"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)["data"]
    assert data["provider_verified"] is False
    assert data["recovery"]["dispatch_authorized"] is False
    assert data["recovery"]["counts"]["attested_no_effect"] == 1
