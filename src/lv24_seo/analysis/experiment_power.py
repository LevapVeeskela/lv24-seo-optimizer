"""Planning-only normal approximation for paired experiment evidence."""

from __future__ import annotations

import math
from pathlib import Path
from statistics import NormalDist
from typing import Any

from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.experiments import MAX_PAIRS, MIN_PAIRS, read_protocol
from lv24_seo.core.envelope import partial

NORMAL = NormalDist()
Z = NORMAL.inv_cdf(0.975)
REPORT_CAP = 1_000_000_000


def _bounded(value: float, lower: float, upper: float) -> float:
    if type(value) not in (int, float) or not lower <= value <= upper or not math.isfinite(value):
        raise _invalid("invalid finite power-planning assumption")
    return float(value)


def plan_experiment_power(
    path: Path,
    protocol_sha256: str,
    *,
    assumed_effect: float,
    pair_sd: float,
    target_power: float = 0.8,
    design_effect: float = 1.0,
    strict: bool = False,
) -> dict[str, Any]:
    """Plan a nominal lower 95% bound above practical MDE, not a zero-null test."""
    p = read_protocol(path, protocol_sha256)
    effect = _bounded(assumed_effect, -1_000_000, 1_000_000)
    sd = _bounded(pair_sd, 0.000001, 1_000_000)
    power = _bounded(target_power, 0.5, 0.999)
    design = _bounded(design_effect, 1, 1000)
    n = len(p["pairs"])
    mde = p["mde"]
    gap = effect - mde
    inflated_sd = sd * math.sqrt(design)
    se = inflated_sd / math.sqrt(n)
    achieved = NORMAL.cdf(gap / se - Z)
    half_width = Z * se

    # Guard extreme thresholds without serializing infinity or giant integer results.
    def required(multiplier: float, denominator: float) -> int | None:
        if denominator <= 0 or denominator < multiplier / math.sqrt(REPORT_CAP):
            return None
        return math.ceil((multiplier / denominator) ** 2)

    required_power = required((Z + NORMAL.inv_cdf(power)) * inflated_sd, gap)
    required_width = required(Z * inflated_sd, mde)
    required_pairs = (
        max(MIN_PAIRS, required_power, required_width)
        if required_power is not None and required_width is not None
        else None
    )
    reasons = []
    if gap <= 0:
        reasons.append("assumed_effect_not_above_practical_threshold")
    if required_pairs is None and gap > 0:
        reasons.append("required_pairs_exceed_reporting_bound")
    if required_pairs is not None and required_pairs > MAX_PAIRS:
        reasons.append("required_pairs_exceed_protocol_limit")
    if n < MIN_PAIRS:
        reasons.append("declared_pairs_below_evaluation_minimum")
    if achieved < power:
        reasons.append("declared_pairs_below_target_nominal_power")
    if half_width > mde:
        reasons.append("nominal_interval_too_wide")
    return partial(
        {
            "profile": "paired_normal_power_plan_v1",
            "protocol_sha256": protocol_sha256,
            "dataset_id": p["dataset_id"],
            "metric": p["metric"],
            "declared_pairs": n,
            "practical_mde": mde,
            "assumed_effect": effect,
            "assumed_pair_sd": sd,
            "assumed_design_effect": design,
            "target_power": power,
            "nominal_power": achieved,
            "nominal_half_width": half_width,
            "required_pairs_for_power": required_power,
            "required_pairs_for_width": required_width,
            "required_pairs": required_pairs,
            "maximum_protocol_pairs": MAX_PAIRS,
            "reporting_cap": REPORT_CAP,
            "planning_screen_pass": not reasons,
            "limitations_reasons": reasons,
            "automatic_actions_authorized": False,
        },
        meta={"total": n, "truncated": bool(reasons), "request_count": 0, "data_age_days": None},
        limitations=[
            "Normal known-variance approximation for a two-sided 95% lower bound above MDE.",
            "Pair SD and dependence design effect are assumptions, not estimated by this command.",
            "Nominal power is not actual bootstrap coverage, causal power or pretrend equivalence.",
            "All declared pairs must be eligible; no allowance for missing pairs in evaluation.",
            "No GSC reads, protocol changes, automatic intervention or statistical guarantee.",
        ],
        strict=strict,
    )
