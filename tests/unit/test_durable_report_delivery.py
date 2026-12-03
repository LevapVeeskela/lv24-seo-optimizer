"""Crash/replay and operator reconciliation for durable report delivery."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.report import delivery
from lv24_seo.report.delivery import DeliveryResult, EmailConfig, TelegramConfig, content_hash
from lv24_seo.report.models import Report
from lv24_seo.store import Store

REPORT = Report("weekly", "example.com", "2026-11-01", "2026-11-07", "report")
TELEGRAM = TelegramConfig("test-token", "test-chat")
EMAIL = EmailConfig("smtp.example.com", sender="a@example.com", recipients=("b@example.com",))


def _send(store: Store, report: Report = REPORT, *, force: bool = False) -> DeliveryResult:
    return delivery.deliver(report, telegram=TELEGRAM, store=store, only_on_change=not force)[0]


def _ok(report: Report, cfg: Any) -> DeliveryResult:
    return DeliveryResult("telegram", "sent", content_hash=content_hash(report, cfg.locale))


def _reconcile(store: Store, row: dict[str, Any], resolution: str) -> None:
    store.reconcile_report_delivery(
        row["id"],
        expected_claimed_at=row["claimed_at"],
        expected_status=row["status"],
        resolution=resolution,
        evidence_ref="operator-audit-123",
        workers_stopped=True,
    )


def test_durable_claim_precedes_transport_and_success_is_deduped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        calls = []

        def send(report: Report, cfg: Any) -> DeliveryResult:
            assert not store.conn.in_transaction
            with Store(path) as observer:
                [row] = observer.list_report_deliveries()
                assert row["status"] == "pending"
                calls.append(row["id"])
            return _ok(report, cfg)

        monkeypatch.setattr(delivery, "send_telegram", send)
        result = _send(store)
        assert result.status == "sent"
        assert result.attempt_id == calls[0]
        assert _send(store).status == "skipped"
        assert store.list_report_deliveries() == []
        assert store.list_report_deliveries(unresolved_only=False)[0]["status"] == "sent"
        assert store.was_sent(
            "weekly", "example.com", "2026-11-01..2026-11-07", content_hash(REPORT), "telegram"
        )
        assert _send(store, force=True).status == "sent"
        assert len(calls) == 2
        assert calls[0] != calls[1]


def test_failed_result_retains_hold_across_restart_period_and_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db.sqlite"
    calls = []

    def fail(report: Report, cfg: Any) -> DeliveryResult:
        calls.append(report)
        return DeliveryResult("telegram", "failed", "TimeoutError")

    monkeypatch.setattr(delivery, "send_telegram", fail)
    with Store(path) as store:
        result = _send(store)
        assert result.reason == "delivery_outcome_unknown"
    with Store(path) as store:
        changed = replace(
            REPORT, period_start="2026-11-08", period_end="2026-11-14", headline="new"
        )
        assert _send(store, changed, force=True).reason == "delivery_outcome_unknown"
        [held] = store.list_report_deliveries()
        assert held["status"] == "unknown_outcome"
        assert len(calls) == 1
        with pytest.raises(ValueError):
            store.reconcile_report_delivery(
                held["id"],
                expected_claimed_at=held["claimed_at"],
                expected_status="pending",
                resolution="confirmed_not_sent",
                evidence_ref="audit",
                workers_stopped=True,
            )
        _reconcile(store, held, "confirmed_not_sent")
        assert not store.finish_report_delivery(held["id"], accepted=True)
        monkeypatch.setattr(delivery, "send_telegram", _ok)
        assert _send(store).status == "sent"
        rows = store.list_report_deliveries(unresolved_only=False)
        assert [row["status"] for row in rows] == ["sent", "failed_safe"]
        assert rows[1]["evidence_ref"] == "operator-audit-123"


def test_crash_after_claim_is_not_replayed_and_attested_sent_dedupes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        claim, attempt_id = store.claim_report_delivery(
            "weekly",
            "example.com",
            "2026-11-01..2026-11-07",
            content_hash(REPORT),
            "telegram",
        )
        assert claim == "claimed"
        assert attempt_id is not None
    monkeypatch.setattr(delivery, "send_telegram", lambda *_: pytest.fail("replayed"))
    with Store(path) as store:
        assert _send(store).reason == "delivery_outcome_unknown"
        [row] = store.list_report_deliveries()
        _reconcile(store, row, "confirmed_sent")
        assert _send(store).status == "skipped"
        assert not store.finish_report_delivery(attempt_id, accepted=False)


def test_concurrent_sender_does_not_hold_sqlite_write_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path):
        pass
    entered, release = Event(), Event()
    calls = []

    def send(report: Report, cfg: Any) -> DeliveryResult:
        calls.append(report)
        entered.set()
        assert release.wait(10)
        return _ok(report, cfg)

    monkeypatch.setattr(delivery, "send_telegram", send)

    def run() -> DeliveryResult:
        with Store(path) as store:
            return _send(store)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run)
        try:
            assert entered.wait(10)
            second = pool.submit(run)
            assert second.result(timeout=5).reason == "delivery_outcome_unknown"
        finally:
            release.set()
        assert first.result(timeout=10).status == "sent"
    assert len(calls) == 1


def test_journal_failure_after_acceptance_keeps_hold_and_never_reports_durable_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        calls = []

        def send(report: Report, cfg: Any) -> DeliveryResult:
            calls.append(report)
            return _ok(report, cfg)

        monkeypatch.setattr(delivery, "send_telegram", send)
        store.conn.execute(
            """CREATE TRIGGER fail_accept BEFORE INSERT ON sends
            BEGIN SELECT RAISE(ABORT, 'injected commit failure'); END"""
        )
        store.conn.commit()
        assert _send(store).reason == "delivery_outcome_unknown"
        assert _send(store, force=True).reason == "delivery_outcome_unknown"
        assert len(calls) == 1
        [row] = store.list_report_deliveries()
        assert row["status"] == "unknown_outcome"


def test_legacy_success_and_independent_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        store.record_send(
            "weekly", "example.com", "2026-11-01..2026-11-07", content_hash(REPORT), "telegram"
        )
        monkeypatch.setattr(delivery, "send_telegram", lambda *_: pytest.fail("legacy replay"))
        monkeypatch.setattr(delivery, "send_email", lambda *_: DeliveryResult("email", "failed"))
        assert _send(store).status == "skipped"
        results = delivery.deliver(REPORT, email=EMAIL, telegram=TELEGRAM, store=store)
        assert [r.status for r in results] == ["failed", "skipped"]
        [held] = store.list_report_deliveries()
        assert held["channel"] == "email"


def test_memory_or_outer_transaction_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delivery, "send_telegram", lambda *_: pytest.fail("not durable"))
    with Store(":memory:") as store:
        assert _send(store).reason == "delivery_ledger_unavailable"
    with Store(tmp_path / "db.sqlite") as store, store.atomic():
        assert _send(store).reason == "delivery_ledger_unavailable"


def test_migration_and_operator_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[project]\nname = "Example"\n[storage]\ndata_dir = "./data"\n', encoding="utf-8"
    )
    path = tmp_path / "data" / "seo.sqlite3"
    path.parent.mkdir()
    with Store(path) as store:
        store.conn.execute("DROP TABLE report_delivery_attempts")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 12")
        store.conn.commit()
    with Store(path) as store:
        status, attempt_id = store.claim_report_delivery(
            "weekly", "example.com", "period", "digest", "email"
        )
        assert status == "claimed"
        [row] = store.list_report_deliveries()
    runner = CliRunner()
    import json

    args = ["--config", str(cfg), "--json"]
    result = runner.invoke(app, ["report", "delivery-attempts", *args])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["data"]["attempts"] == [row]
    reconcile = [
        "report",
        "reconcile-delivery",
        "--attempt-id",
        str(attempt_id),
        "--claimed-at",
        row["claimed_at"],
        "--status",
        "pending",
        "--resolution",
        "confirmed_not_sent",
        "--evidence-ref",
        "audit",
        *args,
    ]
    assert runner.invoke(app, reconcile).exit_code != 0
    result = runner.invoke(app, [*reconcile, "--allow-write", "--confirm-workers-stopped"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["data"]["provider_verified"] is False
    with Store(path) as store:
        assert store.list_report_deliveries() == []
        assert store.list_report_deliveries(unresolved_only=False)[0]["status"] == "failed_safe"
