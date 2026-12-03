"""Atomic transfer of a mixed recovery hold; fake executors only."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lv24_seo.core.errors import INVALID_INPUT, QUOTA_EXCEEDED, WRITE_OUTCOME_UNKNOWN, SeoError
from lv24_seo.core.quota import LocalQuotaReservation
from lv24_seo.core.timeutil import utc_now
from lv24_seo.core.write_gate import WriteGate, WritePlan
from lv24_seo.store import Store
from lv24_seo.store.db import migrate

TARGET = "example.com"
URLS = ["https://example.com/a", "https://example.com/b", "https://example.com/c"]


def _mixed(store: Store, kind: str = "recrawl") -> tuple[int, str]:
    assert store.claim_provider_write(kind, TARGET, "job", "digest", attempt_urls=URLS) == "claimed"
    attempt = store.active_indexing_attempt(kind, TARGET, "job", "digest")
    if kind == "recrawl":
        store.begin_indexing_dispatch(attempt, 0, URLS[0])
        store.finish_indexing_dispatch(attempt, 0, URLS[0], "accepted", task_id="receipt")
    else:
        store.begin_indexing_batch_dispatch(attempt, 0, URLS[:1])
        store.finish_indexing_batch_dispatch(attempt, 0, URLS[:1], accepted=True)
    digest = store.preview_indexing_settlement(attempt)["snapshot_hash"]
    assert (
        store.settle_indexing_attempt(
            attempt, expected_snapshot_hash=digest, evidence_ref="audit", workers_stopped=True
        )["outcome"]
        == "mixed_held"
    )
    return attempt, digest


def _plan(
    source: int, digest: str, kind: str = "recrawl", urls: list[str] | None = None
) -> WritePlan:
    return WritePlan(
        kind,
        TARGET,
        "recover exact remaining URLs",
        {
            "urls": URLS[1:] if urls is None else urls,
            "recovery": {"attempt_id": source, "snapshot_hash": digest},
        },
    )


def _apply(store: Store, plan: WritePlan, execute, *, quota=None):
    gate = WriteGate(allow_write=True, secret="test-recovery", store=store)
    return gate.apply(
        plan,
        gate.plan(plan).confirm_token,
        idempotency_key=f"indexing-recovery:{plan.payload['recovery']['attempt_id']}",
        execute=execute,
        quota=quota,
        recovery=True,
    )


def test_handoff_executes_only_exact_membership_and_keeps_audit(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        source, digest = _mixed(store)
        plan = _plan(source, digest)
        calls = []

        def execute(actual: WritePlan):
            link = store.get_indexing_recovery_handoff(source)
            assert link is not None
            child = link["successor_attempt_id"]
            assert (
                store.claim_provider_write("recrawl", TARGET, "force", "new") == "unknown_outcome"
            )
            assert store.claim_provider_write("recrawl", TARGET, "job", "digest") == "conflict"
            for i, url in enumerate(actual.payload["urls"]):
                store.begin_indexing_dispatch(child, i, url)
                calls.append(url)
                store.finish_indexing_dispatch(child, i, url, "accepted", task_id="receipt")

        assert _apply(store, plan, execute).status == "applied"
        assert calls == URLS[1:]
        assert _apply(store, plan, execute).status == "skipped"
        assert calls == URLS[1:]
    with Store(path) as store:
        assert {r["status"] for r in store.list_provider_writes(unresolved_only=False)} == {
            "sent",
            "recovery_transferred",
        }
        assert store.list_provider_writes() == []
        assert store.get_indexing_settlement(source)["outcome"] == "mixed_held"
        assert store.list_indexing_attempt_items(source)[0]["status"] == "accepted"


@pytest.mark.parametrize("urls", [URLS, URLS[:1], URLS[1:2], URLS[1:][::-1]])
def test_wrong_membership_cannot_dispatch(tmp_path: Path, urls: list[str]) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        source, digest = _mixed(store)
        calls = []
        with pytest.raises(SeoError) as caught:
            _apply(store, _plan(source, digest, urls=urls), calls.append)
        assert caught.value.code == INVALID_INPUT
        assert calls == []
        assert store.get_indexing_recovery_handoff(source) is None
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"


def test_quota_denial_and_audit_failure_are_atomic(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        source, digest = _mixed(store, "indexnow")
        plan = _plan(source, digest, "indexnow")
        calls = []
        with pytest.raises(SeoError) as caught:
            _apply(
                store, plan, calls.append, quota=LocalQuotaReservation("indexnow", "submit", 2, 1)
            )
        assert caught.value.code == QUOTA_EXCEEDED
        store.conn.execute(
            """CREATE TRIGGER injected BEFORE INSERT ON indexing_recovery_handoffs
            BEGIN SELECT RAISE(ABORT, 'injected'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            _apply(
                store, plan, calls.append, quota=LocalQuotaReservation("indexnow", "submit", 2, 2)
            )
        assert calls == []
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 0
        assert len(store.list_provider_writes(unresolved_only=False)) == 1
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
        assert store.get_indexing_recovery_handoff(source) is None


def test_lost_response_remains_held_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        source, digest = _mixed(store, "indexnow")
        plan = _plan(source, digest, "indexnow")

        def fail(_):
            child = store.get_indexing_recovery_handoff(source)["successor_attempt_id"]
            store.begin_indexing_batch_dispatch(child, 0, URLS[1:])
            raise TimeoutError("response lost")

        with pytest.raises(SeoError) as caught:
            _apply(store, plan, fail, quota=LocalQuotaReservation("indexnow", "submit", 2, 2))
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
    with Store(path) as store:
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 2
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
        assert (
            store.claim_provider_write("indexnow", TARGET, "next-day", "other") == "unknown_outcome"
        )
        with pytest.raises(SeoError) as caught:
            _apply(
                store,
                plan,
                lambda _: pytest.fail("replayed"),
                quota=LocalQuotaReservation("indexnow", "submit", 2, 5),
            )
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN


def test_concurrent_transfer_only_one_wins_and_migration(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with Store(path) as store:
        source, digest = _mixed(store)
        store.conn.execute("DROP TABLE indexing_recovery_handoffs")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 11")
        store.conn.commit()
    with Store(path) as store:
        assert migrate(store.conn) == []

    def claim(_: int) -> str:
        with Store(path) as store:
            return store.claim_indexing_recovery(
                source, digest, "recrawl", TARGET, f"indexing-recovery:{source}", "child", URLS[1:]
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, range(2))) == ["claimed", "unknown_outcome"]
    with Store(path) as store:
        assert (
            store.claim_provider_write("recrawl", TARGET, f"indexing-recovery:{source}", "child")
            == "conflict"
        )
        assert len(store.list_provider_writes()) == 1


def test_recovery_context_cannot_use_ordinary_gate(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        source, digest = _mixed(store)
        plan = _plan(source, digest)
        gate = WriteGate(allow_write=True, secret="test-recovery", store=store)
        with pytest.raises(SeoError) as caught:
            gate.apply(
                plan, gate.plan(plan).confirm_token, execute=lambda _: pytest.fail("dispatched")
            )
        assert caught.value.code == INVALID_INPUT
        assert store.get_indexing_recovery_handoff(source) is None


def test_stale_snapshot_wrong_target_and_missing_quota_rejected(tmp_path: Path) -> None:
    with Store(tmp_path / "db.sqlite") as store:
        source, digest = _mixed(store, "indexnow")
        quota = LocalQuotaReservation("indexnow", "submit", 2, 2)
        plans = [
            (_plan(source, "stale", "indexnow"), quota),
            (
                WritePlan(
                    "indexnow", "other.example", "wrong", _plan(source, digest, "indexnow").payload
                ),
                quota,
            ),
            (_plan(source, digest, "indexnow"), None),
            (_plan(source, digest, "indexnow"), LocalQuotaReservation("indexnow", "submit", 1, 2)),
        ]
        for plan, reservation in plans:
            with pytest.raises(SeoError) as caught:
                _apply(store, plan, lambda _: pytest.fail("dispatched"), quota=reservation)
            assert caught.value.code == INVALID_INPUT
        assert store.get_indexing_recovery_handoff(source) is None
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 0
