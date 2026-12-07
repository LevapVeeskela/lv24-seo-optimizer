"""Experimental longer weekday history with explicit volatility abstention."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from statistics import median
from typing import Any

from lv24_seo.analysis.decay import _invalid, _period
from lv24_seo.analysis.statistical_evidence import provenance, validate_pair
from lv24_seo.core.envelope import partial

WEEKS = 8
MIN_CENTER = 20
MAX_RELATIVE_MAD = 0.20
RELATIVE_FLOOR = 0.30
SCALE = 1.4826
SIGMA_MULTIPLIER = 4.0


def robust_daily_anomalies(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """Frozen 56-day baseline, 7-day holdout; no adaptation using holdout."""
    old, new = validate_pair(
        previous,
        current,
        dimensions=["date"],
        aggregation="byProperty",
        equal_windows=False,
    )
    ps, pe = _period(previous)
    cs, ce = _period(current)
    if (pe - ps).days != WEEKS * 7 - 1 or (ce - cs).days != 6:
        raise _invalid("robust anomaly report requires 56 training days and 7 holdout days")
    history = {date.fromisoformat(r["date"]): r for r in old}
    observed = {date.fromisoformat(r["date"]): r for r in new}
    results: list[dict[str, Any]] = []
    capped = previous["coverage"] == "truncated" or current["coverage"] == "truncated"
    for offset in range(7):
        day = cs + timedelta(days=offset)
        baseline = [history.get(day - timedelta(days=7 * k)) for k in range(1, WEEKS + 1)]
        row = observed.get(day)
        for metric in ("clicks", "impressions"):
            item: dict[str, Any] = {"date": day.isoformat(), "metric": metric}
            if row is None or any(v is None for v in baseline) or capped:
                item.update(state="unknown", reason="missing_or_capped_evidence")
            else:
                values = [v[metric] for v in baseline if v is not None]
                center = median(values)
                mad = median(abs(v - center) for v in values)
                relative = SCALE * mad / center if center else None
                delta = row[metric] - center
                threshold = max(10.0, RELATIVE_FLOOR * center, SIGMA_MULTIPLIER * SCALE * mad)
                item.update(
                    observed=row[metric],
                    weekday_median=center,
                    mad=mad,
                    relative_scaled_mad=relative,
                    delta=delta,
                    threshold=threshold,
                )
                if center < MIN_CENTER:
                    item.update(state="low_volume", reason="baseline_below_minimum")
                elif relative is not None and relative > MAX_RELATIVE_MAD:
                    item.update(state="abstained", reason="high_baseline_volatility")
                elif abs(delta) >= threshold:
                    item.update(state="alert", reason="outside_fixed_robust_threshold")
                else:
                    item.update(state="within_threshold", reason="inside_fixed_robust_threshold")
            results.append(item)
    scored = sum(r["state"] in {"alert", "within_threshold"} for r in results)
    return partial(
        {
            "profile": "weekday_mad_abstention_experimental_v2",
            "dataset_id": current["dataset_id"],
            "training": provenance(previous),
            "holdout": provenance(current),
            "observations": results,
            "alerts": sum(r["state"] == "alert" for r in results),
            "scored_cells": scored,
            "total_cells": 14,
            "scored_fraction": scored / 14,
            "automatic_alerts_authorized": False,
            "thresholds": {
                "weeks": WEEKS,
                "minimum_center": MIN_CENTER,
                "maximum_relative_scaled_mad": MAX_RELATIVE_MAD,
                "relative_floor": RELATIVE_FLOOR,
                "sigma_multiplier": SIGMA_MULTIPLIER,
            },
        },
        meta={"complete": False, "truncated": scored != 14, "request_count": 0},
        limitations=[
            "Experimental eight-week weekday median/MAD; no holdout adaptation.",
            "High relative baseline variability causes abstention, not a clean result.",
            "No real-site calibration, trend adjustment, causality or automated alerts.",
        ],
        strict=strict,
    )
