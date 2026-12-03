"""Sealed recovery manifests: no provider calls."""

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


def _claim(store: Store) -> int:
    assert (
        store.claim_provider_write("recrawl", TARGET, "job", "digest", attempt_urls=URLS)
        == "claimed"
    )
    return store.active_indexing_attempt("recrawl", TARGET, "job", "digest")


def _settle(store: Store, attempt: int, **overrides: object) -> dict:
    preview = store.preview_indexing_settlement(attempt)
    return store.settle_indexing_attempt(
        attempt,
        **{
            "expected_snapshot_hash": preview["snapshot_hash"],
            "evidence_ref": "local-audit",
            "workers_stopped": True,
            **overrides,
        },
    )


def test_mixed_manifest_fences_and_holds(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        attempt = _claim(store)
        store.begin_indexing_dispatch(attempt, 0, URLS[0])
        store.finish_indexing_dispatch(attempt, 0, URLS[0], "accepted", task_id="receipt")
        store.begin_indexing_dispatch(attempt, 1, URLS[1])
        preview = store.preview_indexing_settlement(attempt)
        assert preview["unresolved_urls"] == [URLS[1]]
        with pytest.raises(ValueError, match="unresolved"):
            _settle(store, attempt)
        parent = store.get_indexing_attempt(attempt)
        assert parent is not None
        item = store.list_indexing_attempt_items(attempt)[1]
        store.reconcile_indexing_item(
            attempt,
            1,
            URLS[1],
            expected_claimed_at=parent["claimed_at"],
            expected_status="dispatching",
            expected_started_at=item["started_at"],
            expected_finished_at=None,
            resolution="confirmed_not_applied",
            evidence_ref="provider-audit",
            workers_stopped=True,
        )
        with pytest.raises(ValueError, match="snapshot changed"):
            _settle(store, attempt, expected_snapshot_hash=preview["snapshot_hash"])
        with pytest.raises(ValueError, match="stop all"):
            _settle(store, attempt, workers_stopped=False)
        manifest = _settle(store, attempt)
        assert manifest["outcome"] == "mixed_held"
        assert manifest["confirmed_urls"] == URLS[:1]
        assert manifest["candidate_urls"] == URLS[1:]
        assert manifest["dispatch_authorized"] is False
    with Store(path) as store:
        assert store.get_indexing_settlement(attempt)["outcome"] == "mixed_held"
        assert store.claim_provider_write("recrawl", TARGET, "force", "new") == "unknown_outcome"
        with pytest.raises(ValueError, match="already settled"):
            _settle(store, attempt)
        with pytest.raises(ValueError, match="no longer owns"):
            store.begin_indexing_dispatch(attempt, 2, URLS[2])
        assert [i["status"] for i in store.list_indexing_attempt_items(attempt)] == [
            "accepted",
            "dispatching",
            "planned",
        ]


def test_no_effect_can_rearm_same_payload(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        attempt = _claim(store)
        assert _settle(store, attempt)["outcome"] == "all_no_effect"
        assert store.claim_provider_write("recrawl", TARGET, "job", "different") == "conflict"
        new = _claim(store)
        assert new != attempt
        with pytest.raises(ValueError, match="no longer owns"):
            store.begin_indexing_dispatch(attempt, 0, URLS[0])


def test_all_applied_settlement_after_crash(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        attempt = _claim(store)
        for ordinal, url in enumerate(URLS):
            store.begin_indexing_dispatch(attempt, ordinal, url)
            store.finish_indexing_dispatch(attempt, ordinal, url, "accepted", task_id="receipt")
        assert _settle(store, attempt)["outcome"] == "all_applied"
        assert (
            store.claim_provider_write("recrawl", TARGET, "job", "digest", attempt_urls=URLS)
            == "sent"
        )


def test_atomic_settlement_rollback_and_migration(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        attempt = _claim(store)
        store.conn.execute("DROP TABLE indexing_recovery_handoffs")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 11")
        store.conn.execute("DROP TABLE indexing_recovery_settlements")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 10")
        store.conn.commit()
    with Store(path) as store:
        assert migrate(store.conn) == []
        store.conn.execute(
            """CREATE TRIGGER injected BEFORE INSERT ON indexing_recovery_settlements
            BEGIN SELECT RAISE(ABORT, 'injected'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            _settle(store, attempt)
        assert store.list_provider_writes()[0]["status"] == "pending"
        assert store.get_indexing_settlement(attempt) is None


def test_concurrent_settlement_only_one_wins(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        attempt = _claim(store)
        digest = store.preview_indexing_settlement(attempt)["snapshot_hash"]

    def settle(_: int) -> bool:
        with Store(path) as store:
            try:
                store.settle_indexing_attempt(
                    attempt,
                    expected_snapshot_hash=digest,
                    evidence_ref="audit",
                    workers_stopped=True,
                )
            except ValueError:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(settle, range(2))) == [False, True]


def test_cli_preview_and_confirmed_settlement(tmp_path: Path) -> None:
    config = tmp_path / "seo.toml"
    config.write_text(
        '[project]\nname = "Example"\n[storage]\ndata_dir = "./data"\n', encoding="utf-8"
    )
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        attempt = _claim(store)
    args = [
        "indexing",
        "settle-attempt",
        "--attempt-id",
        str(attempt),
        "--config",
        str(config),
        "--json",
    ]
    runner = CliRunner()
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    manifest = json.loads(preview.output)["data"]
    assert manifest["candidate_urls"] == URLS
    assert manifest["dispatch_authorized"] is False
    apply_args = [*args, "--snapshot-hash", manifest["snapshot_hash"], "--evidence-ref", "audit"]
    denied = runner.invoke(app, apply_args)
    assert denied.exit_code == 2, denied.output
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        assert store.list_provider_writes()[0]["status"] == "pending"
        assert store.get_indexing_settlement(attempt) is None
    accepted = runner.invoke(app, [*apply_args, "--allow-write", "--confirm-workers-stopped"])
    assert accepted.exit_code == 0, accepted.output
    assert json.loads(accepted.output)["data"]["outcome"] == "all_no_effect"
    listed = runner.invoke(
        app,
        [
            "indexing",
            "write-attempts",
            "--attempt-id",
            str(attempt),
            "--config",
            str(config),
            "--json",
        ],
    )
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["data"]["settlement"]["outcome"] == "all_no_effect"


def test_mixed_settlement_without_attestation_cannot_bypass_hold(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        attempt = _claim(store)
        store.begin_indexing_dispatch(attempt, 0, URLS[0])
        store.finish_indexing_dispatch(attempt, 0, URLS[0], "accepted", task_id="receipt")
        assert _settle(store, attempt)["outcome"] == "mixed_held"
        claim = store.list_provider_writes()[0]
        for resolution in ("confirmed_applied", "confirmed_not_applied"):
            with pytest.raises(ValueError, match="sealed recovery"):
                store.reconcile_provider_write(
                    "recrawl",
                    TARGET,
                    "job",
                    "digest",
                    expected_claimed_at=claim["sent_at"],
                    expected_status=claim["status"],
                    resolution=resolution,
                    evidence_ref="audit",
                    workers_stopped=True,
                )
        parent = store.get_indexing_attempt(attempt)
        assert parent is not None
        with pytest.raises(ValueError, match="already settled"):
            store.reconcile_indexing_item(
                attempt,
                1,
                URLS[1],
                expected_claimed_at=parent["claimed_at"],
                expected_status="planned",
                expected_started_at=None,
                expected_finished_at=None,
                resolution="confirmed_not_applied",
                evidence_ref="audit",
                workers_stopped=True,
            )
