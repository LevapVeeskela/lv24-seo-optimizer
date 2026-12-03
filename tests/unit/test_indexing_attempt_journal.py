"""Durable Yandex attempt evidence and fail-closed parent resolution."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.errors import WRITE_OUTCOME_UNKNOWN, SeoError
from lv24_seo.core.write_gate import WriteGate, WritePlan, plan_hash
from lv24_seo.store import Store
from lv24_seo.store.db import migrate

TARGET = "https:example.com:443"
URLS = ["https://example.com/a", "https://example.com/b", "https://example.com/c"]
KEY = "job"
PLAN = WritePlan("recrawl", TARGET, "recrawl three URLs", {"urls": URLS})
DIGEST = plan_hash(PLAN)


def _claim(store: Store) -> int:
    assert (
        store.claim_provider_write("recrawl", TARGET, KEY, DIGEST, attempt_urls=URLS) == "claimed"
    )
    return store.active_indexing_attempt("recrawl", TARGET, KEY, DIGEST)


def _states(store: Store, attempt: int) -> list[str]:
    return [row["status"] for row in store.list_indexing_attempt_items(attempt)]


def test_crash_preserves_dispatch_intent_and_undispatched_tail(tmp_path: Path) -> None:
    path = tmp_path / "attempts.db"
    with Store(path) as store:
        attempt = _claim(store)
        store.begin_indexing_dispatch(attempt, 0, URLS[0])
        store.finish_indexing_dispatch(attempt, 0, URLS[0], "accepted", task_id="receipt-1")
        store.begin_indexing_dispatch(attempt, 1, URLS[1])
    with Store(path) as store:
        assert _states(store, attempt) == ["accepted", "dispatching", "planned"]
        assert store.list_indexing_attempt_items(attempt)[0]["task_id"] == "receipt-1"
        assert store.claim_provider_write("recrawl", TARGET, "force", "new") == "unknown_outcome"
        assert not store.mark_send_sent("recrawl", TARGET, KEY, DIGEST, "write")
        with pytest.raises(ValueError, match="not eligible"):
            store.begin_indexing_dispatch(attempt, 1, URLS[1])
        with pytest.raises(ValueError, match="not eligible"):
            store.begin_indexing_dispatch(attempt, 2, URLS[1])
        claim = store.list_provider_writes()[0]
        for resolution in ("confirmed_applied", "confirmed_not_applied"):
            with pytest.raises(ValueError, match="contradicts"):
                store.reconcile_provider_write(
                    "recrawl",
                    TARGET,
                    KEY,
                    DIGEST,
                    expected_claimed_at=claim["sent_at"],
                    expected_status=claim["status"],
                    resolution=resolution,
                    evidence_ref="audit",
                    workers_stopped=True,
                )
        assert store.list_write_reconciliations() == []


def test_membership_insert_failure_rolls_back_claim(tmp_path: Path) -> None:
    with Store(tmp_path / "attempts.db") as store:
        store.conn.execute(
            """CREATE TRIGGER injected BEFORE INSERT ON indexing_attempt_items
               BEGIN SELECT RAISE(ABORT, 'injected'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            _claim(store)
        assert store.list_provider_writes() == []
        assert store.list_indexing_attempts() == []
        with pytest.raises(ValueError, match="unique"):
            store.claim_provider_write("recrawl", TARGET, KEY, DIGEST, attempt_urls=URLS[:1] * 2)


def test_only_one_worker_can_start_same_item(tmp_path: Path) -> None:
    path = tmp_path / "attempts.db"
    with Store(path) as store:
        attempt = _claim(store)

    def begin(_: int) -> bool:
        with Store(path) as store:
            try:
                store.begin_indexing_dispatch(attempt, 0, URLS[0])
            except ValueError:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(begin, range(2))) == [False, True]


def test_gate_refuses_success_if_any_items_unconfirmed(tmp_path: Path) -> None:
    with Store(tmp_path / "attempts.db") as store:
        gate = WriteGate(allow_write=True, secret="synthetic-test-secret", store=store)
        with pytest.raises(SeoError) as caught:
            gate.apply(
                PLAN,
                gate.plan(PLAN).confirm_token,
                execute=lambda _: None,
                idempotency_key=KEY,
                journal_urls=True,
            )
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
        attempt = store.list_indexing_attempts()[0]["id"]
        assert _states(store, attempt) == ["planned"] * 3


def test_rearm_has_new_attempt_and_old_worker_cannot_dispatch(tmp_path: Path) -> None:
    with Store(tmp_path / "attempts.db") as store:
        old = _claim(store)
        claim = store.list_provider_writes()[0]
        store.reconcile_provider_write(
            "recrawl",
            TARGET,
            KEY,
            DIGEST,
            expected_claimed_at=claim["sent_at"],
            expected_status="pending",
            resolution="confirmed_not_applied",
            evidence_ref="audit",
            workers_stopped=True,
        )
        new = _claim(store)
        assert new != old
        with pytest.raises(ValueError, match="no longer owns"):
            store.begin_indexing_dispatch(old, 0, URLS[0])
        assert _states(store, old) == ["planned"] * 3
        for i, url in enumerate(URLS):
            store.begin_indexing_dispatch(new, i, url)
            store.finish_indexing_dispatch(new, i, url, "accepted", task_id=f"receipt-{i}")
        assert store.mark_send_sent("recrawl", TARGET, KEY, DIGEST, "write")
        assert (
            store.claim_provider_write("recrawl", TARGET, KEY, DIGEST, attempt_urls=URLS) == "sent"
        )
        assert len(store.list_indexing_attempts()) == 2


def test_v7_migration_preserves_legacy_unknown_claim(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with Store(path) as store:
        store.record_send("recrawl", TARGET, KEY, DIGEST, "write", status="pending")
        store.conn.execute("DROP TABLE indexing_recovery_handoffs")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 11")
        store.conn.execute("DROP TABLE indexing_recovery_settlements")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 10")
        store.conn.execute("DROP TABLE indexing_item_reconciliations")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 9")
        store.conn.execute("DROP TABLE indexing_attempt_items")
        store.conn.execute("DROP TABLE indexing_attempts")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 8")
        store.conn.commit()
    with Store(path) as store:
        assert migrate(store.conn) == []
        assert store.list_indexing_attempts() == []
        assert store.list_provider_writes()[0]["status"] == "pending"
        assert store.claim_provider_write("recrawl", TARGET, "new", "other") == "unknown_outcome"


def test_cli_attempt_pages_are_bounded_and_local(tmp_path: Path) -> None:
    config = tmp_path / "seo.toml"
    config.write_text(
        '[project]\nname = "Example"\n[storage]\ndata_dir = "./data"\n', encoding="utf-8"
    )
    with Store(tmp_path / "data" / "seo.sqlite3") as store:
        attempt = _claim(store)
    runner = CliRunner()
    args = ["indexing", "write-attempts", "--config", str(config), "--json"]
    listed = runner.invoke(app, args)
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["data"]["attempts"][0]["id"] == attempt
    page = runner.invoke(
        app, [*args, "--attempt-id", str(attempt), "--limit", "1", "--offset", "1"]
    )
    assert page.exit_code == 0, page.output
    payload = json.loads(page.output)
    assert payload["meta"]["truncated"] is True
    assert payload["meta"]["total"] == 3
    assert payload["data"]["items"][0]["url"] == URLS[1]
    missing = runner.invoke(app, [*args, "--attempt-id", "999"])
    assert missing.exit_code == 2


def test_batch_intent_and_receipt_require_exact_atomic_membership(tmp_path: Path) -> None:
    path = tmp_path / "batch.db"
    with Store(path) as store:
        assert (
            store.claim_provider_write("bing_submit", TARGET, KEY, DIGEST, attempt_urls=URLS)
            == "claimed"
        )
        attempt = store.active_indexing_attempt("bing_submit", TARGET, KEY, DIGEST)
        with pytest.raises(ValueError, match="not eligible"):
            store.begin_indexing_batch_dispatch(attempt, 0, [URLS[0], URLS[2]])
        assert _states(store, attempt) == ["planned"] * 3
        store.begin_indexing_batch_dispatch(attempt, 0, URLS[:2])
    with Store(path) as store:
        assert _states(store, attempt) == ["dispatching", "dispatching", "planned"]
        with pytest.raises(ValueError, match="previous batch"):
            store.begin_indexing_batch_dispatch(attempt, 2, URLS[2:])
        with pytest.raises(ValueError, match="entire active chunk"):
            store.finish_indexing_batch_dispatch(attempt, 0, URLS[:1], accepted=True)
        assert _states(store, attempt) == ["dispatching", "dispatching", "planned"]
        store.finish_indexing_batch_dispatch(attempt, 0, URLS[:2], accepted=True)
        store.begin_indexing_batch_dispatch(attempt, 2, URLS[2:])
        store.finish_indexing_batch_dispatch(
            attempt, 2, URLS[2:], accepted=False, error_code="UPSTREAM_UNAVAILABLE"
        )
        assert _states(store, attempt) == ["accepted", "accepted", "unknown_outcome"]
        assert not store.mark_send_sent("bing_submit", TARGET, KEY, DIGEST, "write")
