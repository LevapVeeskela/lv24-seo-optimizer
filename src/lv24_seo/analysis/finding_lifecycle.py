"""Read-only, evidence-scoped lifecycle projection for two stored crawl runs."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from lv24_seo.analysis.canonical_graph import MAX_DECLARATIONS, _identity
from lv24_seo.analysis.clusters import MAX_PAGES, _unique_pairs
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.page_policy import (
    OBSERVATIONS,
    PROFILE,
    RULE_IDS,
    PolicySet,
    _policy_checks,
    encoded,
    fingerprint,
    load_policy,
)
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError

MAX_RUN_BYTES = 2_000_000
_SHA = re.compile(r"[0-9a-f]{64}")
_POLICY_STATES = frozenset({"observed", "violation", "unknown", "not_applicable"})


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _validate_evidence(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "profile",
        "origin",
        "start_url",
        "policy_sha256",
        "crawl_settings_sha256",
        "scope_complete",
        "coverage",
        "rows",
        "sha256",
    }:
        raise ValueError("evidence shape")
    if (
        value["profile"] != PROFILE
        or not _is_sha(value["policy_sha256"])
        or not _is_sha(value["crawl_settings_sha256"])
    ):
        raise ValueError("profile or policy fingerprint")
    if (
        fingerprint({key: item for key, item in value.items() if key != "sha256"})
        != value["sha256"]
    ):
        raise ValueError("evidence fingerprint")
    origin = normalize_page_origin(value["origin"])
    start, host = _identity(value["start_url"])
    if origin != value["origin"] or start != value["start_url"] or host != origin:
        raise ValueError("scope")
    rows, coverage = value["rows"], value["coverage"]
    if not isinstance(rows, list) or len(rows) > MAX_PAGES:
        raise ValueError("rows")
    if not isinstance(coverage, dict) or set(coverage) != {
        "exported",
        "omitted",
        "unknown_observations",
        "unknown_policy_checks",
        "policy_violations",
        "suppressed_observations",
        "crawl_incomplete",
    }:
        raise ValueError("coverage")
    if (
        type(value["scope_complete"]) is not bool
        or type(coverage["crawl_incomplete"]) is not bool
        or any(
            type(coverage[key]) is not int or not 0 <= coverage[key] <= 2**53 - 1
            for key in (
                "exported",
                "omitted",
                "unknown_observations",
                "unknown_policy_checks",
                "policy_violations",
                "suppressed_observations",
            )
        )
        or coverage["exported"] != len(rows)
    ):
        raise ValueError("coverage counts")
    seen: set[str] = set()
    policies = {}
    unknown = unknown_policies = violations = suppressed = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "url",
            "snapshot_sha256",
            "noindex",
            "canonical_state",
            "canonical_targets",
            "policy",
            "policy_checks",
            "observations",
        }:
            raise ValueError("row shape")
        url, host = _identity(row["url"])
        if url != row["url"] or host != origin or url in seen:
            raise ValueError("row identity")
        seen.add(url)
        observations = row["observations"]
        checks = row["policy_checks"]
        if not isinstance(observations, dict) or set(observations) != set(RULE_IDS):
            raise ValueError("rule profile")
        if not isinstance(checks, dict) or set(checks) != {"indexability", "canonical"}:
            raise ValueError("policy checks")
        if not all(isinstance(s, str) and s in OBSERVATIONS for s in observations.values()):
            raise ValueError("rule observation")
        if not all(isinstance(s, str) and s in _POLICY_STATES for s in checks.values()):
            raise ValueError("policy check state")
        digest = row["snapshot_sha256"]
        if digest is not None and not _is_sha(digest):
            raise ValueError("snapshot hash")
        if digest is None and any(s != "not_evaluated" for s in observations.values()):
            raise ValueError("missing snapshot")
        # A claimed pass must carry the corresponding narrow positive/negative fact.
        noindex = row["noindex"]
        canonical = row["canonical_state"]
        if noindex is not None and type(noindex) is not bool:
            raise ValueError("noindex fact")
        if not isinstance(canonical, str) or canonical not in {
            "unknown",
            "no_declaration",
            "self",
            "single",
            "conflicting",
        }:
            raise ValueError("canonical fact")
        targets = row["canonical_targets"]
        if canonical == "unknown":
            if targets is not None:
                raise ValueError("unknown canonical targets")
        else:
            if not isinstance(targets, list) or len(targets) > MAX_DECLARATIONS:
                raise ValueError("canonical target bounds")
            normalized = [_identity(target)[0] for target in targets]
            if normalized != targets or sorted(set(normalized)) != targets:
                raise ValueError("canonical target identity")
            expected_state = (
                "no_declaration"
                if not targets
                else "conflicting"
                if len(targets) > 1
                else "self"
                if targets[0] == url
                else "single"
            )
            if expected_state != canonical:
                raise ValueError("canonical state mismatch")
        if digest is None and (noindex is not None or canonical != "unknown"):
            raise ValueError("facts without snapshot")
        policy = None
        if row["policy"] is not None:
            policy_set = load_policy(
                encoded(
                    {
                        "version": 1,
                        "origin": origin,
                        "pages": [row["policy"]],
                    }
                )
            )
            policy = policy_set.pages.get(url)
            if policy is None or policy.as_dict() != row["policy"]:
                raise ValueError("policy row mismatch")
            policies[url] = policy
        if checks != _policy_checks(policy, row if digest is not None else None):
            raise ValueError("policy check mismatch")
        if observations["noindex-on-200"] == "suppressed" and (
            policy is None
            or policy.expected_indexability != "noindex"
            or checks["indexability"] != "observed"
        ):
            raise ValueError("suppression lacks matching policy")
        if observations["canonical-mismatch"] == "suppressed" and (
            policy is None
            or policy.canonical_behavior != "target"
            or checks["canonical"] != "observed"
        ):
            raise ValueError("suppression lacks matching policy")
        for rule, fact in (
            ("noindex-on-200", noindex),
            (
                "canonical-mismatch",
                True if canonical == "single" else False if canonical == "self" else None,
            ),
        ):
            state = observations[rule]
            if (state == "pass" and fact is not False) or (
                state in {"fail", "suppressed"} and fact is not True
            ):
                raise ValueError("observation contradicts fact")
        unknown += sum(s == "not_evaluated" for s in observations.values())
        unknown_policies += sum(s == "unknown" for s in checks.values())
        violations += sum(s == "violation" for s in checks.values())
        suppressed += sum(s == "suppressed" for s in observations.values())
    if (
        unknown != coverage["unknown_observations"]
        or unknown_policies != coverage["unknown_policy_checks"]
        or violations != coverage["policy_violations"]
        or suppressed != coverage["suppressed_observations"]
    ):
        raise ValueError("unknown counts")
    if not coverage["omitted"] and PolicySet(origin, policies).sha256 != value["policy_sha256"]:
        raise ValueError("policy fingerprint mismatch")
    if value["scope_complete"] and (
        not rows
        or start not in seen
        or coverage["crawl_incomplete"]
        or coverage["omitted"]
        or unknown
        or unknown_policies
        or any(row["snapshot_sha256"] is None for row in rows)
    ):
        raise ValueError("inconsistent completeness")
    return value


def _aware(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("naive timestamp")
    return parsed


def read_finding_runs(
    db_path: Path,
    previous_id: int,
    current_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read both run records in one query-only transaction; never migrate or create."""
    if not 0 < previous_id < current_id <= 2**63 - 1:
        raise _invalid("expected two increasing distinct crawl run IDs")
    if not db_path.is_file():
        raise _invalid("workspace evidence database unavailable")
    try:
        with closing(
            sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            selected = read_finding_runs_on_connection(conn, previous_id, current_id)
            conn.rollback()
            return selected
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError, AttributeError) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot read valid stored finding observations"
        ) from exc


def read_finding_runs_on_connection(
    conn: sqlite3.Connection,
    previous_id: int,
    current_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate two runs within the caller's existing transaction."""
    if not 0 < previous_id < current_id <= 2**63 - 1:
        raise _invalid("expected two increasing distinct crawl run IDs")
    return (
        _read_finding_run_on_connection(conn, previous_id),
        _read_finding_run_on_connection(conn, current_id),
    )


def _read_finding_run_on_connection(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    size = conn.execute(
        "SELECT length(CAST(stats_json AS BLOB)) FROM runs WHERE id = ? AND kind = 'crawl'",
        (run_id,),
    ).fetchone()
    if size is None or size[0] is None or size[0] > MAX_RUN_BYTES:
        raise _invalid("crawl run evidence missing or exceeds read limit")
    row = conn.execute(
        "SELECT id, property_id, status, started_at, finished_at, stats_json "
        "FROM runs WHERE id = ? AND kind = 'crawl'",
        (run_id,),
    ).fetchone()
    if row is None:
        raise _invalid("crawl run not found")
    run = dict(row)
    stats = json.loads(run.pop("stats_json"), object_pairs_hook=_unique_pairs)
    if not isinstance(stats, dict) or "finding_observations" not in stats:
        raise _invalid("crawl run has no explicit finding observations")
    try:
        evidence = _validate_evidence(stats["finding_observations"])
    except SeoError as exc:
        raise ValueError("invalid stored observation URL") from exc
    if (
        run["status"] not in {"ok", "partial"}
        or not isinstance(run["property_id"], str)
        or not run["property_id"]
        or _aware(run["finished_at"]) < _aware(run["started_at"])
        or (
            evidence["scope_complete"]
            and (
                run["status"] != "ok"
                or stats.get("truncated") is not False
                or stats.get("errors") != 0
                or stats.get("blocked") != 0
            )
        )
    ):
        raise ValueError("run metadata")
    run["evidence"] = evidence
    return run


def read_finding_run(db_path: Path, run_id: int) -> dict[str, Any]:
    """Read one validated stored crawl run without creating or migrating a DB."""
    if type(run_id) is not int or not 0 < run_id <= 2**63 - 1:
        raise _invalid("invalid crawl run ID")
    if not db_path.is_file():
        raise _invalid("workspace evidence database unavailable")
    try:
        with closing(
            sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            selected = _read_finding_run_on_connection(conn, run_id)
            conn.rollback()
            return selected
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError, AttributeError) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot read valid stored finding observations"
        ) from exc


def project_lifecycle(
    previous: dict[str, Any],
    current: dict[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    old, new = previous["evidence"], current["evidence"]
    if (
        previous["property_id"] != current["property_id"]
        or any(
            old[key] != new[key]
            for key in ("origin", "start_url", "profile", "policy_sha256", "crawl_settings_sha256")
        )
        or _aware(previous["finished_at"]) > _aware(current["started_at"])
    ):
        raise _invalid(
            "finding runs require the same scope and policy and nonoverlapping time order"
        )
    old_rows = {row["url"]: row for row in old["rows"]}
    new_rows = {row["url"]: row for row in new["rows"]}
    findings = []
    counts: Counter[str] = Counter()
    for url in sorted(old_rows.keys() | new_rows.keys()):
        for rule_id in RULE_IDS:
            before = old_rows.get(url, {}).get("observations", {}).get(rule_id, "not_evaluated")
            after = new_rows.get(url, {}).get("observations", {}).get(rule_id, "not_evaluated")
            if before not in {"fail", "suppressed"} and after not in {"fail", "suppressed"}:
                continue
            if after == "suppressed":
                state, reason = "suppressed", "explicit_matching_policy"
            elif after == "fail":
                state = (
                    "still_present"
                    if before == "fail"
                    else "regressed"
                    if before in {"pass", "suppressed"}
                    else "detected"
                )
                reason = "explicit_current_failure"
            elif after == "pass" and before == "fail" and new["scope_complete"]:
                state, reason = "resolved", "explicit_pass_in_complete_current_scope"
            else:
                state, reason = (
                    "not_observed",
                    (
                        "partial_current_scope"
                        if after == "pass" and not new["scope_complete"]
                        else "no_applicable_current_finding_transition"
                    ),
                )
            counts[state] += 1
            findings.append(
                {
                    "url": url,
                    "rule_id": rule_id,
                    "state": state,
                    "reason": reason,
                    "previous": before,
                    "current": after,
                    "previous_snapshot_sha256": old_rows.get(url, {}).get("snapshot_sha256"),
                    "current_snapshot_sha256": new_rows.get(url, {}).get("snapshot_sha256"),
                }
            )
    incomplete = (
        not old["scope_complete"] or not new["scope_complete"] or bool(counts["not_observed"])
    )
    return partial(
        {
            "profile": "finding_lifecycle_pair_v1",
            "site_wide_complete": False,
            "property_id": current["property_id"],
            "crawl_settings_sha256": new["crawl_settings_sha256"],
            "origin": new["origin"],
            "start_url": new["start_url"],
            "policy_sha256": new["policy_sha256"],
            "previous_run": {
                "id": previous["id"],
                "sha256": old["sha256"],
                "scope_complete": old["scope_complete"],
                "coverage": old["coverage"],
            },
            "current_run": {
                "id": current["id"],
                "sha256": new["sha256"],
                "scope_complete": new["scope_complete"],
                "coverage": new["coverage"],
            },
            "counts": {
                state: counts[state]
                for state in (
                    "detected",
                    "still_present",
                    "not_observed",
                    "resolved",
                    "regressed",
                    "suppressed",
                )
            },
            "findings": findings,
        },
        meta={
            "source": "stored_crawl_run_observations",
            "request_count": 0,
            "total": len(findings),
            "truncated": incomplete,
            "complete": not incomplete,
            "data_age_days": None,
        },
        limitations=[
            "Pairwise projection of two narrow rules, not the live issue or task state.",
            "Only explicit applicable pass in a complete current run resolves a prior failure.",
            "Missing URL, unsupported evidence or partial run never resolves by absence.",
            "Policy and crawl settings fingerprints must match; no migration or writes.",
            "Hashes check record consistency, not authenticity or live provider state.",
            "Accepted, ignored and task states are untouched; URLs may contain query parameters.",
        ],
        strict=strict,
    )


def compare_finding_runs(
    db_path: Path,
    previous_id: int,
    current_id: int,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    previous, current = read_finding_runs(db_path, previous_id, current_id)
    return project_lifecycle(previous, current, strict=strict)
