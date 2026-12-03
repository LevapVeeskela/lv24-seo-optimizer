"""Offline tests for the ADR-0003 write gate.

Covers the token maths (round-trip, expiry, tampering, wrong secret), the two-phase
dry-run/apply flow, the ``WRITE_DISABLED`` opt-in and the idempotent store ledger.
No provider is contacted: ``execute`` is a local callable.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lv24_seo.core.errors import (
    CONFIRM_REQUIRED,
    INVALID_INPUT,
    WRITE_DISABLED,
    WRITE_OUTCOME_UNKNOWN,
    SeoError,
)
from lv24_seo.core.write_gate import (
    WriteGate,
    WritePlan,
    make_token,
    plan_hash,
    verify_token,
)
from lv24_seo.store import Store

SECRET = "unit-test-write-secret"
URLS = ["https://example.com/a", "https://example.com/b"]

PLAN = WritePlan(
    action="indexnow",
    target="example.com",
    summary="submit 2 URL(s) to IndexNow for example.com",
    payload={"host": "example.com", "key": "abc123", "urls": list(URLS)},
)


class FakeLedger:
    """Minimal pending/sent ledger: the first claim wins, repeats return ``False``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.released: list[tuple[str, str, str, str, str]] = []
        self.completed: list[tuple[str, str, str, str, str]] = []
        self._slots: dict[tuple[str, str, str, str, str], str] = {}

    def claim_provider_write(
        self, kind: str, property_id: str, period: str, content_hash: str
    ) -> str:
        slot = (kind, property_id, period, content_hash, "write")
        if any(k[:3] == slot[:3] and k[3] != content_hash for k in self._slots):
            return "conflict"
        if self.record_send(kind, property_id, period, content_hash, "write", status="pending"):
            return "claimed"
        return "sent" if self._slots[slot] == "sent" else "unknown_outcome"

    def mark_provider_write_unknown(
        self, kind: str, property_id: str, period: str, content_hash: str
    ) -> bool:
        slot = (kind, property_id, period, content_hash, "write")
        if self._slots.get(slot) != "pending":
            return False
        self._slots[slot] = "unknown_outcome"
        return True

    def record_send(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        channel: str,
        *,
        status: str = "sent",
    ) -> bool:
        self.calls.append(
            {
                "kind": kind,
                "property_id": property_id,
                "period": period,
                "content_hash": content_hash,
                "channel": channel,
                "status": status,
            }
        )
        slot = (kind, property_id, period, content_hash, channel)
        if slot in self._slots:
            return False
        self._slots[slot] = status
        return True

    def mark_send_sent(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        channel: str,
    ) -> bool:
        slot = (kind, property_id, period, content_hash, channel)
        if self._slots.get(slot) != "pending":
            return False
        self._slots[slot] = "sent"
        self.completed.append(slot)
        return True

    def release_send(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        channel: str,
    ) -> bool:
        slot = (kind, property_id, period, content_hash, channel)
        if self._slots.get(slot) != "pending":
            return False
        del self._slots[slot]
        self.released.append(slot)
        return True

    def status(self, slot: tuple[str, str, str, str, str]) -> str | None:
        return self._slots.get(slot)


def _gate(*, allow_write: bool = True, store: object | None = None) -> WriteGate:
    return WriteGate(allow_write=allow_write, secret=SECRET, store=store)


# -- plan hash -------------------------------------------------------------------------------


def test_plan_hash_is_canonical_and_covers_payload_and_summary() -> None:
    reordered = WritePlan(
        action=PLAN.action,
        target=PLAN.target,
        summary=PLAN.summary,
        payload={"urls": list(URLS), "key": "abc123", "host": "example.com"},
    )
    changed_urls = replace(
        PLAN,
        payload={"host": "example.com", "key": "abc123", "urls": [URLS[0]]},
    )

    assert plan_hash(PLAN) == plan_hash(reordered)
    assert plan_hash(PLAN) != plan_hash(changed_urls)
    assert plan_hash(PLAN) != plan_hash(replace(PLAN, summary="different summary"))
    assert plan_hash(PLAN) != plan_hash(replace(PLAN, target="other.example"))


# -- tokens ----------------------------------------------------------------------------------


def test_token_round_trip_reports_expiry_boundary() -> None:
    token = make_token(PLAN, SECRET, ttl_seconds=60, now=1000)

    assert token.split(":", 1)[0] == "1060"
    assert verify_token(PLAN, token, SECRET, now=1000) is True
    assert verify_token(PLAN, token, SECRET, now=1059) is True
    assert verify_token(PLAN, token, SECRET, now=1060) is False
    assert SECRET not in token


def test_expired_token_is_rejected() -> None:
    token = make_token(PLAN, SECRET, ttl_seconds=5, now=2000)

    assert verify_token(PLAN, token, SECRET, now=2006) is False


def test_changed_plan_invalidates_the_token() -> None:
    token = make_token(PLAN, SECRET, now=1000)
    changed = replace(PLAN, payload={"host": "example.com", "key": "abc123", "urls": [URLS[0]]})

    assert verify_token(changed, token, SECRET, now=1000) is False
    assert verify_token(replace(PLAN, target="evil.example"), token, SECRET, now=1000) is False


def test_wrong_secret_is_rejected() -> None:
    token = make_token(PLAN, SECRET, now=1000)

    assert verify_token(PLAN, token, "another-secret", now=1000) is False


@pytest.mark.parametrize(
    "token",
    ["", "not-a-token", "1000:", "1000:zzzz", "1000:" + "0" * 63, "1000:" + "f" * 65],
)
def test_malformed_tokens_are_rejected(token: str) -> None:
    assert verify_token(PLAN, token, SECRET, now=1000) is False


def test_empty_secret_disables_token_creation_and_verification() -> None:
    with pytest.raises(SeoError) as caught:
        make_token(PLAN, "   ")

    assert caught.value.code == WRITE_DISABLED
    assert "LV24_SEO_WRITE_SECRET" in caught.value.message

    with pytest.raises(SeoError) as caught:
        verify_token(PLAN, "1000:" + "0" * 64, "")

    assert caught.value.code == WRITE_DISABLED


def test_non_positive_ttl_is_invalid_input() -> None:
    with pytest.raises(SeoError) as caught:
        make_token(PLAN, SECRET, ttl_seconds=0)

    assert caught.value.code == INVALID_INPUT


def test_gate_repr_never_contains_the_secret() -> None:
    gate = _gate()

    assert SECRET not in repr(gate)
    assert "allow_write=True" in repr(gate)
    assert "store=none" in repr(gate)


# -- plan / dry run --------------------------------------------------------------------------


def test_plan_requires_an_explicit_opt_in() -> None:
    gate = _gate(allow_write=False)

    with pytest.raises(SeoError) as caught:
        gate.plan(PLAN)

    assert caught.value.code == WRITE_DISABLED
    assert "--allow-write" in (caught.value.next_action or "")


def test_plan_rejects_an_unknown_action() -> None:
    with pytest.raises(SeoError) as caught:
        _gate().plan(replace(PLAN, action="delete_everything"))

    assert caught.value.code == INVALID_INPUT


def test_plan_rejects_an_empty_target() -> None:
    with pytest.raises(SeoError) as caught:
        _gate().plan(replace(PLAN, target="   "))

    assert caught.value.code == INVALID_INPUT


def test_dry_run_returns_the_plan_and_a_token() -> None:
    result = _gate().plan(PLAN)

    assert result.status == "dry_run"
    assert result.plan == PLAN
    assert result.confirm_token
    assert result.reason == ""
    assert result.detail["plan_hash"] == plan_hash(PLAN)
    assert result.detail["ttl_seconds"] == 300
    assert plan_hash(PLAN) not in result.confirm_token


# -- apply -----------------------------------------------------------------------------------


def test_apply_verifies_the_token_and_runs_execute_once() -> None:
    gate = _gate(store=FakeLedger())
    token = gate.plan(PLAN).confirm_token
    seen: list[WritePlan] = []

    def execute(plan: WritePlan) -> dict[str, Any]:
        seen.append(plan)
        return {"queued": len(plan.payload["urls"])}

    result = gate.apply(PLAN, token, execute=execute)

    assert result.status == "applied"
    assert result.plan == PLAN
    assert result.detail == {"result": {"queued": 2}}
    assert seen == [PLAN]


def test_apply_without_execute_refuses_without_claiming() -> None:
    ledger = FakeLedger()
    gate = _gate(store=ledger)
    token = gate.plan(PLAN).confirm_token
    with pytest.raises(SeoError) as caught:
        gate.apply(PLAN, token)
    assert caught.value.code == WRITE_DISABLED
    assert ledger.calls == []


def test_apply_without_store_refuses_before_execution() -> None:
    gate = _gate()
    seen: list[WritePlan] = []
    with pytest.raises(SeoError) as caught:
        gate.apply(PLAN, gate.plan(PLAN).confirm_token, execute=seen.append)
    assert caught.value.code == WRITE_DISABLED
    assert seen == []


def test_apply_with_a_wrong_token_requires_confirmation() -> None:
    gate = _gate()
    gate.plan(PLAN)
    called: list[WritePlan] = []

    with pytest.raises(SeoError) as caught:
        gate.apply(PLAN, "wrong-token", execute=called.append)

    assert caught.value.code == CONFIRM_REQUIRED
    assert "wrong-token" not in str(caught.value)
    assert called == []


def test_apply_with_a_token_for_a_changed_plan_requires_confirmation() -> None:
    gate = _gate()
    token = gate.plan(PLAN).confirm_token
    changed = replace(PLAN, payload={"host": "example.com", "key": "abc123", "urls": [URLS[0]]})

    with pytest.raises(SeoError) as caught:
        gate.apply(changed, token)

    assert caught.value.code == CONFIRM_REQUIRED


def test_apply_with_an_expired_token_requires_confirmation() -> None:
    gate = _gate()
    expired = make_token(PLAN, SECRET, ttl_seconds=1, now=1000)

    with pytest.raises(SeoError) as caught:
        gate.apply(PLAN, expired)

    assert caught.value.code == CONFIRM_REQUIRED


def test_apply_without_allow_write_is_refused_even_with_a_valid_token() -> None:
    token = make_token(PLAN, SECRET)

    with pytest.raises(SeoError) as caught:
        _gate(allow_write=False).apply(PLAN, token)

    assert caught.value.code == WRITE_DISABLED


def test_apply_with_a_missing_token_requires_confirmation() -> None:
    with pytest.raises(SeoError) as caught:
        _gate().apply(PLAN, "")

    assert caught.value.code == CONFIRM_REQUIRED


# -- idempotency ledger ----------------------------------------------------------------------


def test_duplicate_apply_is_skipped_without_calling_execute_again() -> None:
    ledger = FakeLedger()
    gate = _gate(store=ledger)
    token = gate.plan(PLAN).confirm_token
    calls: list[WritePlan] = []

    def execute(plan: WritePlan) -> dict[str, Any]:
        calls.append(plan)
        return {"queued": 2}

    # gitleaks mistakes the positional variable `token` followed by a key assignment for a secret.
    job = "job-1"
    first = gate.apply(PLAN, token, idempotency_key=job, execute=execute)
    second = gate.apply(PLAN, token, idempotency_key=job, execute=execute)

    assert first.status == "applied"
    assert second.status == "skipped"
    assert second.reason == "duplicate"
    assert calls == [PLAN]
    assert len(ledger.calls) == 2
    assert ledger.calls[0] == {
        "kind": "indexnow",
        "property_id": "example.com",
        "period": "job-1",
        "content_hash": plan_hash(PLAN),
        "channel": "write",
        "status": "pending",
    }
    assert ledger.calls[1]["status"] == "pending"
    assert ledger.status(("indexnow", "example.com", "job-1", plan_hash(PLAN), "write")) == "sent"
    assert ledger.completed == [("indexnow", "example.com", "job-1", plan_hash(PLAN), "write")]


def test_ambiguous_execute_blocks_retry_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "write.db"
    calls: list[WritePlan] = []

    def failing(plan: WritePlan) -> dict[str, Any]:
        calls.append(plan)
        raise RuntimeError("response lost after send")

    with Store(path) as store:
        gate = _gate(store=store)
        token = gate.plan(PLAN).confirm_token
        with pytest.raises(SeoError) as caught:
            gate.apply(PLAN, token, idempotency_key="job-1", execute=failing)
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
        assert caught.value.retryable is False
        row = store.conn.execute("SELECT status FROM sends").fetchone()
        assert row["status"] == "unknown_outcome"

    with Store(path) as store:
        gate = _gate(store=store)
        with pytest.raises(SeoError) as caught:
            gate.apply(PLAN, token, idempotency_key="job-1", execute=calls.append)
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
        assert calls == [PLAN]


def test_same_key_different_payload_is_rejected(tmp_path: Path) -> None:
    calls: list[WritePlan] = []
    with Store(tmp_path / "write.db") as store:
        gate = _gate(store=store)
        gate.apply(PLAN, gate.plan(PLAN).confirm_token, idempotency_key="job", execute=calls.append)
        changed = replace(PLAN, payload={**PLAN.payload, "urls": [URLS[0]]})
        with pytest.raises(SeoError) as caught:
            gate.apply(
                changed,
                gate.plan(changed).confirm_token,
                idempotency_key="job",
                execute=calls.append,
            )
        assert caught.value.code == INVALID_INPUT
        assert calls == [PLAN]


def test_pending_claim_survives_restart_and_blocks_execution(tmp_path: Path) -> None:
    path = tmp_path / "write.db"
    with Store(path) as store:
        assert (
            store.claim_provider_write(PLAN.action, PLAN.target, "job", plan_hash(PLAN))
            == "claimed"
        )
    with Store(path) as store:
        gate = _gate(store=store)
        calls: list[WritePlan] = []
        with pytest.raises(SeoError) as caught:
            gate.apply(
                PLAN, gate.plan(PLAN).confirm_token, idempotency_key="job", execute=calls.append
            )
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
        assert calls == []


def test_journal_failure_does_not_report_success_or_allow_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Store(tmp_path / "write.db") as store:
        gate = _gate(store=store)
        token = gate.plan(PLAN).confirm_token
        calls: list[WritePlan] = []
        monkeypatch.setattr(store, "mark_send_sent", lambda *args: False)
        with pytest.raises(SeoError) as caught:
            gate.apply(PLAN, token, execute=calls.append)
        assert caught.value.code == WRITE_OUTCOME_UNKNOWN
        with pytest.raises(SeoError):
            gate.apply(PLAN, token, execute=calls.append)
        assert calls == [PLAN]


def test_successful_execute_leaves_a_sent_claim_and_blocks_a_second_apply() -> None:
    ledger = FakeLedger()
    gate = _gate(store=ledger)
    token = gate.plan(PLAN).confirm_token
    calls: list[WritePlan] = []

    def execute(plan: WritePlan) -> dict[str, Any]:
        calls.append(plan)
        return {"queued": 2}

    first = gate.apply(PLAN, token, idempotency_key="job-1", execute=execute)
    second = gate.apply(PLAN, token, idempotency_key="job-1", execute=execute)

    assert first.status == "applied"
    assert second.status == "skipped"
    assert second.reason == "duplicate"
    assert calls == [PLAN]


def test_default_idempotency_period_is_the_plan_hash() -> None:
    ledger = FakeLedger()
    gate = _gate(store=ledger)
    token = gate.plan(PLAN).confirm_token

    gate.apply(PLAN, token, execute=lambda _: None)

    assert ledger.calls[0]["period"] == plan_hash(PLAN)


def test_store_without_record_send_is_invalid_input() -> None:
    gate = _gate(store=object())
    token = gate.plan(PLAN).confirm_token

    with pytest.raises(SeoError) as caught:
        gate.apply(PLAN, token, execute=lambda _: None)

    assert caught.value.code == INVALID_INPUT


# -- rendering -------------------------------------------------------------------------------


def test_gate_result_to_dict_hides_empty_optional_fields() -> None:
    dry_run = _gate().plan(PLAN).to_dict()

    assert dry_run["status"] == "dry_run"
    assert dry_run["plan"]["action"] == "indexnow"
    assert ":" in dry_run["confirm_token"]
    assert len(dry_run["confirm_token"].rsplit(":", 1)[1]) == 64
    assert "reason" not in dry_run
    assert "detail" in dry_run


def test_concurrent_claims_bind_one_payload(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "race.db"
    with Store(path):
        pass
    digests = [plan_hash(PLAN), plan_hash(replace(PLAN, summary="different plan"))]

    def claim(digest: str) -> str:
        with Store(path) as store:
            return store.claim_provider_write(PLAN.action, PLAN.target, "job", digest)

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(claim, digests))
    assert sorted(outcomes) == ["claimed", "conflict"]
    with Store(path) as store:
        assert store.conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 1


def test_claim_inside_outer_transaction_is_refused(tmp_path: Path) -> None:
    with Store(tmp_path / "write.db") as store:
        with store.atomic(), pytest.raises(ValueError, match="committed transaction"):
            store.claim_provider_write(PLAN.action, PLAN.target, "job", plan_hash(PLAN))
        assert store.conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 0


def test_unresolved_target_cannot_be_bypassed_with_new_key(tmp_path: Path) -> None:
    with Store(tmp_path / "write.db") as store:
        assert store.claim_provider_write("indexnow", "example.com", "day1", "hash1") == "claimed"
        assert (
            store.claim_provider_write("indexnow", "example.com", "force", "hash2")
            == "unknown_outcome"
        )
        assert store.mark_provider_write_unknown("indexnow", "example.com", "day1", "hash1")
        assert (
            store.claim_provider_write("indexnow", "example.com", "day2", "hash3")
            == "unknown_outcome"
        )
        assert store.claim_provider_write("indexnow", "other.example", "day2", "hash3") == "claimed"
