"""Explicit fixed-window paired SEO experiment, a descriptive association only."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from lv24_seo.analysis.canonical_graph import _identity
from lv24_seo.analysis.clusters import _unique_pairs
from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.statistical_evidence import provenance, validate_collection
from lv24_seo.core.envelope import partial
from lv24_seo.store.collection_reads import read_collection_triplet

MAX_PROTOCOL_BYTES = 2_000_000
MIN_PAIRS = 20
MAX_PAIRS = 200
BOOTSTRAP_REPLICATES = 2000
BOOTSTRAP_SEED = 20261209
_SHA = re.compile(r"[a-f0-9]{64}")
CONFOUNDERS = ("concurrent_release", "algorithm_change", "tracking_change", "cohort_interference")


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid("experiment thresholds must be numbers")
    if not math.isfinite(value) or not 0 < value <= 1_000_000:
        raise _invalid("experiment thresholds must be positive bounded finite numbers")
    return float(value)


def _sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def load_protocol(raw: bytes, expected_sha256: str) -> dict[str, Any]:
    if len(raw) > MAX_PROTOCOL_BYTES or not _sha(expected_sha256):
        raise _invalid("invalid experiment protocol size or expected SHA-256")
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise _invalid("experiment protocol SHA-256 mismatch")
    try:
        p = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(p, dict)
            or set(p) - {"shared_shock_bound"}
            != {
                "version",
                "hypothesis",
                "dataset_id",
                "pre1_start",
                "window_days",
                "metric",
                "direction",
                "mde",
                "max_pretrend",
                "pairs",
                "stopping_rule",
            }
            or type(p["version"]) is not int
            or p["version"] not in {1, 2}
            or ("shared_shock_bound" in p) != (p["version"] == 2)
        ):
            raise ValueError("protocol shape")
        if not _sha(p["dataset_id"]):
            raise ValueError("dataset")
        if (
            not isinstance(p["hypothesis"], str)
            or not p["hypothesis"].strip()
            or len(p["hypothesis"]) > 2000
        ):
            raise ValueError("hypothesis")
        start = date.fromisoformat(p["pre1_start"])
        if start.isoformat() != p["pre1_start"]:
            raise ValueError("date")
        days = p["window_days"]
        if type(days) is not int or days not in {7, 14, 21, 28}:
            raise ValueError("window")
        _ = start + timedelta(days=3 * days - 1)
        if p["metric"] != "clicks_per_page_day" or p["direction"] != "increase":
            raise ValueError("metric or direction")
        if p["stopping_rule"] != "fixed_three_windows_no_early_stop":
            raise ValueError("stopping rule")
        if p["version"] == 2:
            p["shared_shock_bound"] = _number(p["shared_shock_bound"])
        p["mde"] = _number(p["mde"])
        p["max_pretrend"] = _number(p["max_pretrend"])
        if p["max_pretrend"] > p["mde"]:
            raise ValueError("pretrend tolerance")
        pairs = p["pairs"]
        if not isinstance(pairs, list) or not 1 <= len(pairs) <= MAX_PAIRS:
            raise ValueError("pair count")
        seen: set[str] = set()
        origins: set[str] = set()
        for pair in pairs:
            if not isinstance(pair, dict) or set(pair) != {"treatment", "control"}:
                raise ValueError("pair shape")
            for role in ("treatment", "control"):
                url, origin = _identity(pair[role])
                if url != pair[role] or url in seen or len(url) > 4096:
                    raise ValueError("duplicate or noncanonical page identity")
                seen.add(url)
                origins.add(origin)
        if len(origins) != 1:
            raise ValueError("one explicit origin required")
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise _invalid("invalid fixed experiment protocol") from exc
    return p


def read_protocol(path: Path, expected_sha256: str) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected regular experiment protocol file")
        with path.open("rb") as f:
            raw = f.read(MAX_PROTOCOL_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read experiment protocol") from exc
    return load_protocol(raw, expected_sha256)


def _interval(values: list[float]) -> list[float]:
    rng = random.Random(BOOTSTRAP_SEED)  # noqa: S311 - reproducible resampling
    n = len(values)
    draws = sorted(sum(rng.choices(values, k=n)) / n for _ in range(BOOTSTRAP_REPLICATES))
    return [draws[int(0.025 * BOOTSTRAP_REPLICATES)], draws[int(0.975 * BOOTSTRAP_REPLICATES) - 1]]


def evaluate_experiment(
    protocol: Mapping[str, Any],
    protocol_sha256: str,
    collections: Sequence[Mapping[str, Any]],
    *,
    confounders: Mapping[str, str],
    strict: bool = False,
) -> dict[str, Any]:
    if len(collections) != 3 or len({c.get("collection_id") for c in collections}) != 3:
        raise _invalid("require three distinct chronological collections")
    if set(confounders) != set(CONFOUNDERS) or any(
        state not in {"clear", "present", "unknown"} for state in confounders.values()
    ):
        raise _invalid("all four confounder checks require clear, present or unknown")
    start = date.fromisoformat(protocol["pre1_start"])
    days = protocol["window_days"]
    windows = []
    for i, c in enumerate(collections):
        rows, (ps, pe) = validate_collection(c, dimensions=["page"], aggregation="byPage")
        if (
            c["dataset_id"] != protocol["dataset_id"]
            or c["metadata"]["row_cap"] != collections[0]["metadata"]["row_cap"]
            or ps != start + timedelta(days=i * days)
            or pe != ps + timedelta(days=days - 1)
        ):
            raise _invalid("collection does not match fixed experiment context and window")
        windows.append({r["page"]: r for r in rows})
    effects = []
    pretrends = []
    pair_results = []
    low = missing = 0
    for pair in protocol["pairs"]:
        treatment, control = pair["treatment"], pair["control"]
        if any(treatment not in w or control not in w for w in windows):
            missing += 1
            pair_results.append({**pair, "state": "unknown"})
            continue
        t = [w[treatment]["clicks"] / days for w in windows]
        control_values = [w[control]["clicks"] / days for w in windows]
        if any(
            w[url]["impressions"] < 100 or w[url]["clicks"] < 10
            for w in windows[:2]
            for url in (treatment, control)
        ):
            low += 1
            pair_results.append({**pair, "state": "low_baseline_volume"})
            continue
        pretrend = (t[1] - t[0]) - (control_values[1] - control_values[0])
        effect = (t[2] - t[1]) - (control_values[2] - control_values[1])
        pretrends.append(pretrend)
        effects.append(effect)
        pair_results.append(
            {
                **pair,
                "state": "observed",
                "treatment_clicks_per_day": t,
                "control_clicks_per_day": control_values,
                "pretrend_did": pretrend,
                "post_did": effect,
            }
        )
    reasons = []
    if any(c["coverage"] == "truncated" for c in collections):
        reasons.append("capped_collection")
    if missing:
        reasons.append("missing_declared_pairs")
    if low:
        reasons.append("low_baseline_volume")
    if len(effects) < MIN_PAIRS:
        reasons.append("insufficient_pairs")
    if any(v != "clear" for v in confounders.values()):
        reasons.append("confounders_not_cleared")
    pretrend_mean = mean(pretrends) if pretrends else None
    pretrend_ci = _interval(pretrends) if len(pretrends) >= MIN_PAIRS else None
    pretrend_ok = bool(
        pretrend_ci
        and pretrend_ci[0] >= -protocol["max_pretrend"]
        and pretrend_ci[1] <= protocol["max_pretrend"]
    )
    if not pretrend_ok:
        reasons.append("pretrend_equivalence_not_established")
    effect_mean = mean(effects) if effects else None
    interval = _interval(effects) if len(effects) >= MIN_PAIRS else None
    if interval is not None and interval[1] - interval[0] > 2 * protocol["mde"]:
        reasons.append("interval_too_wide")
    bound = protocol.get("shared_shock_bound")
    guarded_interval = (
        [interval[0] - bound, interval[1] + bound]
        if interval is not None and bound is not None
        else interval
    )
    verdict = "inconclusive"
    if not reasons and guarded_interval is not None:
        if guarded_interval[0] >= protocol["mde"]:
            verdict = "observed_gain_above_mde"
        elif guarded_interval[1] < protocol["mde"]:
            verdict = "observed_gain_below_mde"
        else:
            reasons.append("interval_crosses_mde")
    return partial(
        {
            "profile": "paired_seo_experiment_v" + str(protocol["version"]),
            "protocol_sha256": protocol_sha256,
            "dataset_id": protocol["dataset_id"],
            "hypothesis": protocol["hypothesis"],
            "metric": protocol["metric"],
            "mde": protocol["mde"],
            "max_pretrend": protocol["max_pretrend"],
            "windows": [provenance(c) for c in collections],
            "confounders": dict(confounders),
            "counts": {
                "declared_pairs": len(protocol["pairs"]),
                "observed_pairs": len(effects),
                "missing_pairs": missing,
                "low_baseline_pairs": low,
            },
            "pretrend_mean": pretrend_mean,
            "pretrend_bootstrap95": pretrend_ci,
            "pretrend_equivalence_screen": pretrend_ok,
            "effect_mean": effect_mean,
            "effect_bootstrap95": interval,
            "effect_pair_sd": stdev(effects) if len(effects) > 1 else None,
            "shared_shock_sensitivity": {
                "assumption": "additive differential post-window shock",
                "bound_estimated": False,
                "protocol_bound": bound,
                "conditional_interval": guarded_interval if bound is not None else None,
                "positive_verdict_robustness_margin": (
                    max(0.0, interval[0] - protocol["mde"])
                    if verdict == "observed_gain_above_mde" and interval is not None
                    else None
                ),
                "independence_verified": False,
            },
            "verdict": verdict,
            "limitations_reasons": reasons,
            "pairs": pair_results,
            "technical_fix_verified": False,
            "automatic_actions_authorized": False,
        },
        meta={"complete": False, "truncated": bool(reasons), "request_count": 0},
        limitations=[
            "Caller-defined matched pairs, not randomized allocation; no causal claim.",
            "Protocol hash binds bytes, not a trusted preregistration timestamp.",
            "Fixed equal weekday-balanced windows; no imputed missing pages or early stop.",
            "Nominal pair bootstrap interval assumes independent pairs; dependence can bias it.",
            "Shared differential shocks are not identifiable from three windows; "
            "the robustness margin is conditional, not an estimated shock bound.",
            "MDE/width and pretrend screens are not proof of statistical power or parallel trends.",
            "Confounder checks are caller attestations, not independently verified evidence.",
            "Technical verification and traffic impact are separate; no writes or deployment.",
        ],
        strict=strict,
    )


def evaluate_experiment_file(
    path: Path,
    expected_sha256: str,
    db: Path,
    ids: Sequence[str],
    *,
    confounders: Mapping[str, str],
    strict: bool = False,
) -> dict[str, Any]:
    protocol = read_protocol(path, expected_sha256)
    return evaluate_experiment(
        protocol,
        expected_sha256,
        read_collection_triplet(db, ids),
        confounders=confounders,
        strict=strict,
    )
