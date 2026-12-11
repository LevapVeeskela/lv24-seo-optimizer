"""Explicit local evidence-bound resolution, with atomic idempotent receipts."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lv24_seo.analysis.finding_lifecycle import (
    _aware,
    _is_sha,
    project_lifecycle,
    read_finding_runs_on_connection,
)
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import (
    CONFIG_INVALID,
    CONFIRM_REQUIRED,
    INVALID_INPUT,
    UPSTREAM_UNAVAILABLE,
    WRITE_DISABLED,
    SeoError,
)
from lv24_seo.store.db import SCHEMA_VERSION

MAX_RECEIPT_BYTES = 64_000
LEDGER_VERSION = 13


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _require_schema(conn: sqlite3.Connection) -> None:
    versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    if LEDGER_VERSION not in versions or not versions <= set(range(1, SCHEMA_VERSION + 1)):
        raise SeoError(
            code=CONFIG_INVALID,
            message="finding resolution requires schema 13",
            next_action="Back up and initialize the workspace using the current engine.",
        )


def _get_row(conn: sqlite3.Connection, *, issue: bool, row_id: int) -> dict[str, Any]:
    size_sql = (
        "SELECT length(CAST(coalesce(detail_json,'') || rule_id || property_id || url "
        "|| severity || first_seen || last_seen || state AS BLOB)) FROM issues WHERE id=?"
        if issue
        else "SELECT length(CAST(coalesce(payload_json,'') || kind || rule_id "
        "|| property_id || url "
        "|| created_at || updated_at || state AS BLOB)) FROM tasks WHERE id=?"
    )
    size = conn.execute(size_sql, (row_id,)).fetchone()
    if size is None:
        raise _invalid("selected issue or task does not exist")
    if size[0] is None or size[0] > MAX_RECEIPT_BYTES:
        raise _invalid("selected issue or task exceeds read limit")
    sql = "SELECT * FROM issues WHERE id = ?" if issue else "SELECT * FROM tasks WHERE id = ?"
    row = conn.execute(sql, (row_id,)).fetchone()
    if row is None:
        raise _invalid("selected issue or task does not exist")
    return dict(row)


def _plan(
    conn: sqlite3.Connection,
    previous_id: int,
    current_id: int,
    issue_id: int,
    task_id: int | None,
) -> dict[str, Any]:
    previous, current = read_finding_runs_on_connection(conn, previous_id, current_id)
    projection = project_lifecycle(previous, current)["data"]
    latest = conn.execute(
        "SELECT max(id) FROM runs WHERE kind='crawl' AND property_id=?",
        (current["property_id"],),
    ).fetchone()[0]
    if latest != current_id:
        raise _invalid("current run is not the latest stored crawl for this property")
    # Do not skip any intervening persisted crawl, even without opt-in evidence.
    current_start = _aware(current["started_at"])
    current_end = _aware(current["finished_at"])
    if conn.execute(
        "SELECT 1 FROM runs WHERE kind='crawl' AND property_id=? AND id>? AND id<? LIMIT 1",
        (current["property_id"], previous_id, current_id),
    ).fetchone():
        raise _invalid("resolution requires consecutive property crawl records")
    if not previous["evidence"]["scope_complete"] or not current["evidence"]["scope_complete"]:
        raise _invalid("both crawl observation scopes must be complete")
    if current_end < current_start:
        raise _invalid("invalid current crawl time order")
    issue = _get_row(conn, issue=True, row_id=issue_id)
    if issue["property_id"] != current["property_id"] or issue["state"] != "open":
        raise _invalid("issue must be open and belong to the observed property")
    if not _aware(previous["started_at"]) <= _aware(issue["last_seen"]) < current_start:
        raise _invalid("issue last_seen is not consistent with the previous failure")
    candidates = [
        f
        for f in projection["findings"]
        if f["url"] == issue["url"]
        and f["rule_id"] == issue["rule_id"]
        and f["state"] == "resolved"
        and f["previous"] == "fail"
        and f["current"] == "pass"
    ]
    if len(candidates) != 1:
        raise _invalid("no exact explicit failure-to-pass resolution for selected issue")
    task = None
    if task_id is not None:
        task = _get_row(conn, issue=False, row_id=task_id)
        if (
            any(task[k] != issue[k] for k in ("property_id", "url", "rule_id"))
            or task["state"] not in {"open", "in_progress"}
            or _aware(task["updated_at"]) >= current_start
        ):
            raise _invalid(
                "selected task must match the issue and be eligible before current crawl"
            )
    if conn.execute(
        "SELECT 1 FROM finding_resolution_events WHERE issue_id=? AND current_run_id=?",
        (issue_id, current_id),
    ).fetchone():
        raise _invalid("a resolution receipt already exists for this issue and run")
    return {
        "profile": "finding_resolution_plan_v1",
        "property_id": issue["property_id"],
        "url": issue["url"],
        "rule_id": issue["rule_id"],
        "previous_run": projection["previous_run"],
        "current_run": projection["current_run"],
        "crawl_settings_sha256": projection["crawl_settings_sha256"],
        "policy_sha256": projection["policy_sha256"],
        "start_url": projection["start_url"],
        "previous_started_at": previous["started_at"],
        "previous_finished_at": previous["finished_at"],
        "current_started_at": current["started_at"],
        "current_finished_at": current["finished_at"],
        "finding": candidates[0],
        "issue": {"id": issue_id, "from": "open", "to": "fixed", "row_sha256": fingerprint(issue)},
        "task": None
        if task is None
        else {
            "id": task_id,
            "kind": task["kind"],
            "from": task["state"],
            "to": "verified",
            "row_sha256": fingerprint(task),
        },
    }


def _receipt(row: sqlite3.Row) -> dict[str, Any]:
    raw = row["plan_json"]
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_RECEIPT_BYTES:
        raise _invalid("stored resolution receipt exceeds read limit")
    plan = json.loads(raw)
    if not isinstance(plan, dict) or plan.get("profile") != "finding_resolution_plan_v1":
        raise _invalid("stored resolution receipt profile mismatch")
    if fingerprint(plan) != row["plan_sha256"]:
        raise _invalid("stored resolution receipt fingerprint mismatch")
    if (
        plan["issue"]["id"] != row["issue_id"]
        or (plan["task"]["id"] if plan["task"] else None) != row["task_id"]
        or plan["previous_run"]["id"] != row["previous_run_id"]
        or plan["current_run"]["id"] != row["current_run_id"]
    ):
        raise _invalid("stored resolution receipt identity mismatch")
    _aware(row["applied_at"])
    return {"plan_sha256": row["plan_sha256"], "plan": plan, "applied_at": row["applied_at"]}


def _envelope(
    data: dict[str, Any], *, total: int = 1, truncated: bool = False, strict: bool = False
) -> dict[str, Any]:
    return partial(
        data,
        meta={"total": total, "truncated": truncated, "request_count": 0, "data_age_days": None},
        limitations=[
            "Only explicit complete-scope noindex/canonical failure-to-pass resolution.",
            "One selected issue and optional selected task; protected states never changed.",
            "Receipts describe historical local actions, not current live state.",
            "Fingerprints detect inconsistency, not malicious tampering or provider truth.",
            "No provider calls, automatic task closure or schema migration in these commands.",
        ],
        strict=strict,
    )


def resolve_finding(
    db: Path,
    previous_id: int,
    current_id: int,
    issue_id: int,
    *,
    task_id: int | None = None,
    allow_write: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Plan read-only, or apply exactly one confirmed plan inside BEGIN IMMEDIATE."""
    if not 0 < issue_id <= 2**63 - 1 or (task_id is not None and not 0 < task_id <= 2**63 - 1):
        raise _invalid("invalid issue or task ID")
    if not 0 < previous_id < current_id <= 2**63 - 1:
        raise _invalid("expected two increasing distinct crawl run IDs")
    if expected_sha256 is not None and not allow_write:
        raise SeoError(code=WRITE_DISABLED, message="apply requires --allow-write")
    if allow_write and not _is_sha(expected_sha256):
        raise SeoError(code=CONFIRM_REQUIRED, message="apply requires exact --plan-sha256")
    if not db.is_file():
        raise _invalid("workspace evidence database unavailable")
    try:
        mode = "rw" if allow_write else "ro"
        with closing(
            sqlite3.connect(db.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            if not allow_write:
                conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN IMMEDIATE" if allow_write else "BEGIN")
            _require_schema(conn)
            if allow_write:
                existing = conn.execute(
                    "SELECT plan_sha256,issue_id,task_id,previous_run_id,current_run_id, "
                    "applied_at, "
                    "CASE WHEN length(CAST(plan_json AS BLOB)) <= ? "
                    "THEN plan_json END AS plan_json "
                    "FROM finding_resolution_events WHERE plan_sha256=?",
                    (MAX_RECEIPT_BYTES, expected_sha256),
                ).fetchone()
                if existing is not None:
                    receipt = _receipt(existing)
                    if (
                        existing["issue_id"] != issue_id
                        or existing["task_id"] != task_id
                        or existing["previous_run_id"] != previous_id
                        or existing["current_run_id"] != current_id
                    ):
                        raise _invalid("receipt does not match requested selection")
                    conn.rollback()
                    return _envelope({**receipt, "applied": False, "replayed": True})
            plan = _plan(conn, previous_id, current_id, issue_id, task_id)
            digest = fingerprint(plan)
            raw = json.dumps(plan, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            if len(raw.encode("utf-8")) > MAX_RECEIPT_BYTES:
                raise _invalid("resolution receipt exceeds storage limit")
            if not allow_write:
                conn.rollback()
                return _envelope(
                    {"plan": plan, "plan_sha256": digest, "applied": False, "replayed": False}
                )
            if digest != expected_sha256:
                raise SeoError(
                    code=CONFIRM_REQUIRED, message="resolution plan changed; preview again"
                )
            stamp = datetime.now(UTC).isoformat(timespec="seconds")
            if (
                conn.execute(
                    "UPDATE issues SET state='fixed' WHERE id=? AND state='open'", (issue_id,)
                ).rowcount
                != 1
            ):
                raise _invalid("issue transition conflict")
            if (
                task_id is not None
                and conn.execute(
                    "UPDATE tasks SET state='verified',updated_at=? WHERE id=? "
                    "AND state IN ('open','in_progress')",
                    (stamp, task_id),
                ).rowcount
                != 1
            ):
                raise _invalid("task transition conflict")
            conn.execute(
                "INSERT INTO finding_resolution_events "
                "(plan_sha256,issue_id,task_id,previous_run_id,current_run_id,"
                "plan_json,applied_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (digest, issue_id, task_id, previous_id, current_id, raw, stamp),
            )
            conn.commit()
            return _envelope(
                {
                    "plan": plan,
                    "plan_sha256": digest,
                    "applied_at": stamp,
                    "applied": True,
                    "replayed": False,
                }
            )
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        AttributeError,
    ) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot validate or persist finding resolution"
        ) from exc


def resolution_history(
    db: Path, issue_id: int, *, limit: int = 50, strict: bool = False
) -> dict[str, Any]:
    if not 0 < issue_id <= 2**63 - 1 or not 1 <= limit <= 100 or not db.is_file():
        raise _invalid("invalid finding history selection or unavailable database")
    try:
        with closing(
            sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            _require_schema(conn)
            total = conn.execute(
                "SELECT count(*) FROM finding_resolution_events WHERE issue_id=?", (issue_id,)
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT plan_sha256,issue_id,task_id,previous_run_id,current_run_id, "
                "applied_at, "
                "CASE WHEN length(CAST(plan_json AS BLOB)) <= ? "
                "THEN plan_json END AS plan_json "
                "FROM finding_resolution_events WHERE issue_id=? "
                "ORDER BY current_run_id DESC LIMIT ?",
                (MAX_RECEIPT_BYTES, issue_id, limit),
            )
            receipts = [_receipt(row) for row in rows]
            conn.rollback()
            return _envelope(
                {"issue_id": issue_id, "receipts": receipts},
                total=total,
                truncated=total > len(receipts),
                strict=strict,
            )
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        AttributeError,
    ) as exc:
        raise SeoError(code=UPSTREAM_UNAVAILABLE, message="cannot read resolution history") from exc
