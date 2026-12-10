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


def _trend_forecast(values: list[int]) -> tuple[float, float, float]:
    """Theil-Sen slope on eight chronological same-weekday counts.

    Forecast one week ahead; residual MAD is computed from training only.
    A nonpositive forecast is not silently clipped into a scored baseline.
    """
    slope = median(
        (values[j] - values[i]) / (j - i)
        for i in range(len(values))
        for j in range(i + 1, len(values))
    )
    intercept = median(value - slope * i for i, value in enumerate(values))
    residuals = [value - (intercept + slope * i) for i, value in enumerate(values)]
    residual_center = median(residuals)
    mad = median(abs(value - residual_center) for value in residuals)
    return intercept + slope * len(values), mad, slope


def _select_profile(values: list[int]) -> dict[str, Any]:
    """Frozen training-only rolling origins at weeks 5, 6, 7 (zero-based)."""
    if len(values) != WEEKS:
        raise _invalid("adaptive profile requires eight chronological training values")
    median_errors = []
    trend_errors = []
    positive = True
    for i in range(5, WEEKS):
        prefix = values[:i]
        expected, _, _ = _trend_forecast(prefix)
        positive = positive and expected > 0
        median_errors.append(abs(values[i] - median(prefix)))
        trend_errors.append(abs(values[i] - expected))
    base = sum(median_errors)
    alternative = sum(trend_errors)
    wins = sum(t < m for t, m in zip(trend_errors, median_errors, strict=True))
    use_trend = positive and base > 0 and alternative <= 0.8 * base and wins >= 2
    return {
        "selected": "theil_sen" if use_trend else "median",
        "validation_folds": 3,
        "median_mae": base / 3,
        "trend_mae": alternative / 3,
        "trend_wins": wins,
        "positive_validation_forecasts": positive,
    }


def _weekly_evidence(
    history: dict[date, dict[str, Any]],
    observed: dict[date, dict[str, Any]],
    start: date,
    capped: bool,
    trend: bool,
    adaptive: bool,
) -> list[dict[str, Any]]:
    """Compare entire non-overlapping weeks, never fill absent days or fit the holdout."""
    rows: list[dict[str, Any]] = []
    for metric in ("clicks", "impressions"):
        item: dict[str, Any] = {
            "metric": metric,
            "start": start.isoformat(),
            "end": (start + timedelta(days=6)).isoformat(),
        }
        if capped or len(history) != WEEKS * 7 or len(observed) != 7:
            item.update(state="unknown", reason="missing_or_capped_evidence")
        else:
            values = [
                sum(
                    history[start - timedelta(days=7 * k) + timedelta(days=i)][metric]
                    for i in range(7)
                )
                for k in range(WEEKS, 0, -1)
            ]
            actual = sum(observed[start + timedelta(days=i)][metric] for i in range(7))
            center = median(values)
            mad = median(abs(v - center) for v in values)
            expected = float(center)
            use_trend = trend
            if adaptive:
                selection = _select_profile(values)
                item["profile_selection"] = selection
                use_trend = selection["selected"] == "theil_sen"
            if adaptive:
                item["expected"] = expected
            if use_trend:
                expected, mad, slope = _trend_forecast(values)
                item["weekly_slope"] = slope
            relative = SCALE * mad / expected if expected > 0 else None
            delta = actual - expected
            threshold = max(70.0, RELATIVE_FLOOR * expected, SIGMA_MULTIPLIER * SCALE * mad)
            item.update(
                observed=actual,
                expected=expected,
                training_weekly_median=center,
                mad=mad,
                relative_scaled_mad=relative,
                delta=delta,
                threshold=threshold,
            )
            if use_trend and expected <= 0:
                item.update(state="abstained", reason="nonpositive_trend_forecast")
            elif min(center, expected) < 7 * MIN_CENTER:
                item.update(state="low_volume", reason="weekly_baseline_below_minimum")
            elif relative is not None and relative > MAX_RELATIVE_MAD:
                item.update(state="abstained", reason="high_weekly_baseline_volatility")
            elif abs(delta) >= threshold:
                item.update(state="alert", reason="outside_fixed_weekly_threshold")
            else:
                item.update(state="within_threshold", reason="inside_fixed_weekly_threshold")
        rows.append(item)
    return rows


def robust_daily_anomalies(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    strict: bool = False,
    trend: bool = False,
    weekly: bool = False,
    adaptive: bool = False,
) -> dict[str, Any]:
    """Frozen 56-day baseline, 7-day holdout; no adaptation using holdout."""
    if trend and adaptive:
        raise _invalid("trend and adaptive profiles are mutually exclusive")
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
                forecast = float(center)
                use_trend = trend
                if adaptive:
                    selection = _select_profile(list(reversed(values)))
                    item["profile_selection"] = selection
                    use_trend = selection["selected"] == "theil_sen"
                    item["expected"] = forecast
                if use_trend:
                    forecast, mad, slope = _trend_forecast(list(reversed(values)))
                    item.update(expected=forecast, weekly_slope=slope, residual_mad=mad)
                relative = SCALE * mad / forecast if forecast > 0 else None
                delta = row[metric] - forecast
                threshold = max(10.0, RELATIVE_FLOOR * forecast, SIGMA_MULTIPLIER * SCALE * mad)
                item.update(
                    observed=row[metric],
                    weekday_median=center,
                    mad=mad,
                    relative_scaled_mad=relative,
                    delta=delta,
                    threshold=threshold,
                )
                if use_trend and forecast <= 0:
                    item.update(state="abstained", reason="nonpositive_trend_forecast")
                elif forecast < MIN_CENTER or center < MIN_CENTER:
                    item.update(state="low_volume", reason="baseline_below_minimum")
                elif relative is not None and relative > MAX_RELATIVE_MAD:
                    item.update(state="abstained", reason="high_baseline_volatility")
                elif abs(delta) >= threshold:
                    item.update(state="alert", reason="outside_fixed_robust_threshold")
                else:
                    item.update(state="within_threshold", reason="inside_fixed_robust_threshold")
            results.append(item)
    scored = sum(r["state"] in {"alert", "within_threshold"} for r in results)
    weekly_rows = _weekly_evidence(history, observed, cs, capped, trend, adaptive) if weekly else []
    weekly_scored = sum(r["state"] in {"alert", "within_threshold"} for r in weekly_rows)
    return partial(
        {
            "profile": (
                "weekday_adaptive_mad_experimental_v4"
                if adaptive
                else "weekday_theil_sen_mad_experimental_v3"
                if trend
                else "weekday_mad_abstention_experimental_v2"
            ),
            "dataset_id": current["dataset_id"],
            "training": provenance(previous),
            "holdout": provenance(current),
            "observations": results,
            "alerts": sum(r["state"] == "alert" for r in results),
            "scored_cells": scored,
            "total_cells": 14,
            "scored_fraction": scored / 14,
            "automatic_alerts_authorized": False,
            **(
                {
                    "weekly": {
                        "profile": (
                            "weekly_adaptive_mad_v1"
                            if adaptive
                            else "weekly_theil_sen_mad_v1"
                            if trend
                            else "weekly_mad_v1"
                        ),
                        "observations": weekly_rows,
                        "scored_cells": weekly_scored,
                        "total_cells": 2,
                        "alerts": sum(r["state"] == "alert" for r in weekly_rows),
                    }
                }
                if weekly
                else {}
            ),
            **(
                {
                    "selection_policy": {
                        "profile": "training_rolling_origin_v1",
                        "folds": 3,
                        "minimum_relative_mae_improvement": 0.20,
                        "minimum_trend_wins": 2,
                        "model_promotion_authorized": False,
                    }
                }
                if adaptive
                else {}
            ),
            "thresholds": {
                "weeks": WEEKS,
                "minimum_center": MIN_CENTER,
                "maximum_relative_scaled_mad": MAX_RELATIVE_MAD,
                "relative_floor": RELATIVE_FLOOR,
                "sigma_multiplier": SIGMA_MULTIPLIER,
            },
        },
        meta={
            "complete": False,
            "truncated": scored != 14 or (weekly and weekly_scored != 2),
            "request_count": 0,
        },
        limitations=[
            (
                "Experimental training-only rolling-origin median versus Theil-Sen selection."
                if adaptive
                else "Experimental eight-week same-weekday Theil-Sen forecast and residual MAD."
                if trend
                else "Experimental eight-week weekday median/MAD; no holdout adaptation."
            ),
            "High relative baseline variability causes abstention, not a clean result.",
            *(
                [
                    "Three training folds are not independent calibration or model promotion.",
                    "Holdout values never select the profile; no post-hoc fallback.",
                ]
                if adaptive
                else []
            ),
            *(
                [
                    "Weekly totals use eight disjoint training weeks and one full holdout week.",
                    "No imputation, sequential testing, p-values or independence claim.",
                ]
                if weekly
                else []
            ),
            *(
                [
                    "Linear trend extrapolation can fail at regime changes.",
                    "No real-site calibration, causality or automated alerts.",
                ]
                if trend or adaptive
                else ["No real-site calibration, trend adjustment, causality or automated alerts."]
            ),
        ],
        strict=strict,
    )
