"""Bounded read-only inspection of a single content-addressed experiment."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from lv24_seo.analysis.clusters import _unique_pairs
from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.experiment_archive import (
    MAX_RESULT_BYTES,
    _directory,
    _publish,
    _read,
    experiment_write_lock,
    registered_protocol,
    terminal_path,
)
from lv24_seo.analysis.experiments import CONFOUNDERS, MAX_PROTOCOL_BYTES, _sha, load_protocol
from lv24_seo.analysis.page_policy import encoded
from lv24_seo.core.envelope import partial

MAX_DIRECTORY_ENTRIES = 1024
MAX_RESULTS = 32
MAX_TOTAL_BYTES = 16_000_000
_VERDICTS = {"inconclusive", "observed_gain_above_mde", "observed_gain_below_mde"}


def _summary(raw: bytes, digest: str, protocol: dict[str, Any], sha: str) -> dict[str, Any]:
    if hashlib.sha256(raw).hexdigest() != digest:
        raise _invalid("archived result SHA-256 mismatch")
    try:
        envelope = json.loads(raw, object_pairs_hook=_unique_pairs)
        if (
            set(envelope) != {"ok", "data", "meta", "warnings"}
            or envelope["ok"] is not True
            or encoded(envelope) != raw
        ):
            raise ValueError("envelope")
        data, meta = envelope["data"], envelope["meta"]
        if (
            data["profile"] not in {"paired_seo_experiment_v1", "paired_seo_experiment_v2"}
            or data["protocol_sha256"] != sha
            or data["technical_fix_verified"] is not False
            or data["automatic_actions_authorized"] is not False
            or "archive_receipt" in data
            or any(
                data[k] != protocol[k]
                for k in ("dataset_id", "hypothesis", "metric", "mde", "max_pretrend")
            )
            or data["verdict"] not in _VERDICTS
            or meta["request_count"] != 0
            or meta["complete"] is not False
            or type(meta["truncated"]) is not bool
        ):
            raise ValueError("protocol or result identity")
        reasons = data["limitations_reasons"]
        if (
            not isinstance(reasons, list)
            or any(not isinstance(r, str) or not 1 <= len(r) <= 128 for r in reasons)
            or bool(reasons) != meta["truncated"]
            or (data["verdict"] == "inconclusive") != bool(reasons)
        ):
            raise ValueError("verdict state")
        windows = data["windows"]
        if not isinstance(windows, list) or len(windows) != 3:
            raise ValueError("windows")
        ids = []
        start = date.fromisoformat(protocol["pre1_start"])
        days = protocol["window_days"]
        for i, window in enumerate(windows):
            begin = start + timedelta(days=i * days)
            if (
                not _sha(window["collection_id"])
                or window["start"] != begin.isoformat()
                or window["end"] != (begin + timedelta(days=days - 1)).isoformat()
            ):
                raise ValueError("window identity")
            ids.append(window["collection_id"])
        if len(set(ids)) != 3:
            raise ValueError("duplicate windows")
        confounders = data["confounders"]
        if set(confounders) != set(CONFOUNDERS) or any(
            x not in {"clear", "unknown", "present"} for x in confounders.values()
        ):
            raise ValueError("confounders")
        pairs = data["pairs"]
        if not isinstance(pairs, list) or len(pairs) != len(protocol["pairs"]):
            raise ValueError("pair count")
        counts = {
            "declared_pairs": len(pairs),
            "observed_pairs": 0,
            "missing_pairs": 0,
            "low_baseline_pairs": 0,
        }
        states = {
            "observed": "observed_pairs",
            "unknown": "missing_pairs",
            "low_baseline_volume": "low_baseline_pairs",
        }
        for row, expected in zip(pairs, protocol["pairs"], strict=True):
            if any(row[k] != v for k, v in expected.items()):
                raise ValueError("pair identity")
            counts[states[row["state"]]] += 1
        if data["counts"] != counts or any(type(v) is not int for v in data["counts"].values()):
            raise ValueError("pair accounting")
        return {
            "result_sha256": digest,
            "collection_ids": ids,
            "confounders": confounders,
            "verdict": data["verdict"],
            "counts": counts,
            "limitations_reasons": reasons,
            "truncated": meta["truncated"],
        }
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise _invalid("invalid archived experiment result structure or protocol binding") from exc


_REASONS = {
    "completed": {"review_finished"},
    "cancelled": {"intervention_cancelled", "data_unavailable", "protocol_error"},
}
MAX_DECISION_BYTES = 16_000


def _decision_body(sha: str, decision: str, reason: str, hashes: list[str]) -> dict[str, Any]:
    if (
        not isinstance(decision, str)
        or decision not in _REASONS
        or not isinstance(reason, str)
        or reason not in _REASONS[decision]
        or len(hashes) > MAX_RESULTS
        or any(not _sha(h) for h in hashes)
        or len(set(hashes)) != len(hashes)
        or (decision == "completed") != bool(hashes)
    ):
        raise _invalid("invalid terminal experiment decision or result set")
    return {
        "profile": "local_experiment_terminal_v1",
        "protocol_sha256": sha,
        "decision": decision,
        "reason": reason,
        "result_sha256s": sorted(hashes),
        "automatic_actions_authorized": False,
        "trusted_timestamp": False,
    }


def _terminal(root: Path, sha: str, hashes: list[str]) -> dict[str, Any] | None:
    path = terminal_path(root, sha)
    if not os.path.lexists(path):
        return None
    raw = _read(path, MAX_DECISION_BYTES)
    try:
        record = json.loads(raw, object_pairs_hook=_unique_pairs)
        body = _decision_body(sha, record["decision"], record["reason"], hashes)
        digest = hashlib.sha256(encoded(body)).hexdigest()
        if raw != encoded({**body, "decision_sha256": digest}):
            raise ValueError("terminal record identity or result inventory")
        return {**body, "decision_sha256": digest}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid terminal experiment record or result inventory drift") from exc


def inspect_experiment(directory: Path, sha: str, *, strict: bool = False) -> dict[str, Any]:
    root = _directory(directory)
    protocol_path = registered_protocol(root, sha)
    protocol = load_protocol(_read(protocol_path, MAX_PROTOCOL_BYTES), sha)
    prefix = f"result-{sha}-"
    names = []
    try:
        with os.scandir(root) as entries:
            for i, entry in enumerate(entries, start=1):
                if i > MAX_DIRECTORY_ENTRIES:
                    raise _invalid("experiment directory entry budget exceeded")
                if entry.name.lower().startswith(prefix):
                    if (
                        not entry.name.startswith(prefix)
                        or not entry.name.endswith(".json")
                        or not _sha(entry.name[len(prefix) : -5])
                    ):
                        raise _invalid("invalid matching result artifact name")
                    names.append(entry.name)
                    if len(names) > MAX_RESULTS:
                        raise _invalid("experiment result count budget exceeded")
    except OSError as exc:
        raise _invalid("cannot enumerate experiment archive") from exc
    rows = []
    total = 0
    for name in sorted(names):
        raw = _read(root / name, min(MAX_RESULT_BYTES, MAX_TOTAL_BYTES - total))
        total += len(raw)
        digest = name[len(prefix) : -5]
        rows.append({"artifact_name": name, **_summary(raw, digest, protocol, sha)})
    # Check protocol bytes again after enumerating results; trusted quiescent directory required.
    registered_protocol(root, sha)
    state = "registered" if not rows else "evaluated" if len(rows) == 1 else "multiple_results"
    terminal = _terminal(root, sha, [r["result_sha256"] for r in rows])
    return partial(
        {
            "profile": "local_experiment_lifecycle_v1",
            "protocol_sha256": sha,
            "dataset_id": protocol["dataset_id"],
            "declared_pairs": len(protocol["pairs"]),
            "pre1_start": protocol["pre1_start"],
            "window_days": protocol["window_days"],
            "state": state,
            **({"terminal": terminal} if terminal is not None else {}),
            "result_count": len(rows),
            "results": rows,
            "selected_result_sha256": None,
            "trusted_preregistration_timestamp": False,
            "automatic_actions_authorized": False,
        },
        meta={
            "total": len(rows),
            "truncated": state != "evaluated" or any(r["truncated"] for r in rows),
            "request_count": 0,
            "complete": False,
        },
        limitations=[
            "Local hash and structural binding checks only; result statistics are not recomputed.",
            "No trusted timestamp, causal claim, completeness proof or result selection.",
            "Inspect an existing trusted quiescent archive; no writes or network calls.",
            "Registered-only, multiple or inconclusive results are strict-incomplete.",
        ],
        strict=strict,
    )


def decide_experiment(
    directory: Path,
    sha: str,
    *,
    decision: str,
    reason: str,
    expected_results: list[str],
    decision_sha256: str | None = None,
    allow_write: bool = False,
) -> dict[str, Any]:
    root = _directory(directory)
    body = _decision_body(sha, decision, reason, expected_results)
    digest = hashlib.sha256(encoded(body)).hexdigest()
    if (allow_write and decision_sha256 != digest) or (
        decision_sha256 is not None and decision_sha256 != digest
    ):
        raise _invalid("terminal decision SHA-256 mismatch; preview first")
    record = {**body, "decision_sha256": digest}

    def check() -> bool:
        state = inspect_experiment(root, sha)["data"]
        if [r["result_sha256"] for r in state["results"]] != body["result_sha256s"]:
            raise _invalid("stale expected experiment result inventory")
        existing = state.get("terminal")
        if existing is not None and existing != record:
            raise _invalid("experiment already has a different terminal decision")
        return existing is not None

    created = False
    if allow_write:
        with experiment_write_lock(root, sha):
            exists = check()
            if not exists:
                created = _publish(
                    root, terminal_path(root, sha).name, encoded(record), MAX_DECISION_BYTES
                )
            if not check():
                raise _invalid("terminal experiment decision could not be verified")
    else:
        exists = check()
    return partial(
        {
            **record,
            "artifact_name": terminal_path(root, sha).name,
            "recorded": exists or allow_write,
            "created": created,
        },
        meta={"request_count": 0, "complete": False},
        limitations=[
            "Explicit local terminal decision, not a change to any statistical verdict.",
            "No trusted timestamp or external attestation; no deployment or automatic action.",
            "Cooperative writers use an exclusive lock; use a trusted quiescent archive.",
        ],
    )
