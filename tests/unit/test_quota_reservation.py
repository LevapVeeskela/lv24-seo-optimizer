"""Atomic admission to the local indexing quota; no live provider calls."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lv24_seo.core.errors import QUOTA_EXCEEDED, WRITE_OUTCOME_UNKNOWN, SeoError
from lv24_seo.core.quota import LocalQuotaReservation
from lv24_seo.core.timeutil import utc_now
from lv24_seo.core.write_gate import WriteGate, WritePlan
from lv24_seo.store import Store

TARGET = "example.com"


def test_two_connections_cannot_overbook(tmp_path: Path) -> None:
    path = tmp_path / "quota.db"
    with Store(path):
        pass
    quota = LocalQuotaReservation("gsc", "inspect", 1, 1)

    def reserve(_: int) -> bool:
        with Store(path) as store:
            return store.reserve_local_quota(TARGET, quota)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [False, True]
    with Store(path) as store:
        assert store.get_quota_usage("gsc", TARGET, utc_now().date(), "inspect") == 1


def test_claim_and_quota_debit_are_atomic(tmp_path: Path) -> None:
    with Store(tmp_path / "quota.db") as store:
        quota = LocalQuotaReservation("indexnow", "submit", 2, 2)
        store.conn.execute(
            """CREATE TRIGGER injected BEFORE INSERT ON sends
               BEGIN SELECT RAISE(ABORT, 'injected failure'); END"""
        )
        store.conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            store.claim_provider_write("indexnow", TARGET, "job", "digest", quota=quota)
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 0
        assert store.list_provider_writes() == []
        store.conn.execute("DROP TRIGGER injected")
        store.conn.commit()
        assert (
            store.claim_provider_write("indexnow", TARGET, "job", "digest", quota=quota)
            == "claimed"
        )
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 2
        assert store.mark_send_sent("indexnow", TARGET, "job", "digest", "write")
        assert (
            store.claim_provider_write("indexnow", TARGET, "job", "digest", quota=quota) == "sent"
        )
        assert (
            store.claim_provider_write("indexnow", TARGET, "job2", "new", quota=quota)
            == "quota_exceeded"
        )
        assert len(store.list_provider_writes(unresolved_only=False)) == 1


def test_exhaustion_is_not_ambiguous_and_never_dispatches(tmp_path: Path) -> None:
    with Store(tmp_path / "quota.db") as store:
        gate = WriteGate(allow_write=True, secret="synthetic-test-secret", store=store)
        plan = WritePlan("indexnow", TARGET, "submit", {"urls": ["https://example.com/a"]})
        calls = []
        with pytest.raises(SeoError) as caught:
            gate.apply(
                plan,
                gate.plan(plan).confirm_token,
                execute=calls.append,
                quota=LocalQuotaReservation("indexnow", "submit", 1, 0),
            )
        assert caught.value.code == QUOTA_EXCEEDED
        assert calls == []
        assert store.list_provider_writes(unresolved_only=False) == []


def test_lost_response_retains_quota_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "quota.db"
    quota = LocalQuotaReservation("indexnow", "submit", 1, 2)
    plan = WritePlan("indexnow", TARGET, "submit", {"urls": ["https://example.com/a"]})

    def fail_after_dispatch(_plan: WritePlan) -> None:
        raise TimeoutError("synthetic timeout")

    with Store(path) as store:
        gate = WriteGate(allow_write=True, secret="synthetic-test-secret", store=store)
        with pytest.raises(SeoError) as caught:
            gate.apply(
                plan, gate.plan(plan).confirm_token, execute=fail_after_dispatch, quota=quota
            )
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
    with Store(path) as store:
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 1
        assert store.list_provider_writes()[0]["status"] == "unknown_outcome"
        assert (
            store.claim_provider_write("indexnow", TARGET, "new", "new", quota=quota)
            == "unknown_outcome"
        )
        assert store.get_quota_usage("indexnow", TARGET, utc_now().date(), "submit") == 1


def test_reservation_uses_existing_counter_and_never_refunds(tmp_path: Path) -> None:
    path = tmp_path / "quota.db"
    with Store(path) as store:
        store.increment_quota_usage("gsc", TARGET, utc_now().date(), "inspect", 2)
        assert not store.reserve_local_quota(TARGET, LocalQuotaReservation("gsc", "inspect", 2, 3))
        assert store.reserve_local_quota(TARGET, LocalQuotaReservation("gsc", "inspect", 1, 3))
    with Store(path) as store:
        assert not store.reserve_local_quota(TARGET, LocalQuotaReservation("gsc", "inspect", 1, 3))
        assert store.get_quota_usage("gsc", TARGET, utc_now().date(), "inspect") == 3
