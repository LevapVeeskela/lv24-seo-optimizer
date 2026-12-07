"""Select stored CWV snapshots and exact, disjoint CrUX collection-period pairs."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from lv24_seo.analysis.cwv import DEVICES, normalize_template

PERIOD_ACCURACY = "crux_field_28d_provider_period"
MIRROR_PREFIX = PERIOD_ACCURACY + ":"
HISTORY_DAYS = 90


def collection_period(first: object, last: object) -> tuple[str, str] | None:
    """Accept only explicit canonical ISO dates spanning 28 inclusive days."""
    if not isinstance(first, str) or not isinstance(last, str):
        return None
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except ValueError:
        return None
    if first != start.isoformat() or last != end.isoformat() or (end - start).days != 27:
        return None
    return first, last


def _value(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def select_stored_rows(
    daily: Sequence[Mapping[str, Any]],
    windows: Sequence[Mapping[str, Any]],
    *,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """One current row per URL/device/metric; one matched cohort per template metric.

    Daily fetch dates are not collection dates. A mirror marker identifies the
    exact provider window, and is verified against the stored window value.
    Legacy daily observations remain displayable but never imply a baseline.
    """
    latest: dict[tuple[str, str, str], tuple[str, dict[str, Any]]] = {}
    periods: dict[tuple[str, str, str], dict[tuple[str, str], float]] = {}
    for row in [*daily, *windows]:
        url, metric = row.get("key"), row.get("metric")
        device = str(row.get("scope") or "").strip().casefold()
        if (
            not isinstance(url, str)
            or not url.strip()
            or not isinstance(metric, str)
            or not metric.strip()
            or device not in DEVICES
        ):
            continue
        observed = row.get("date") or row.get("end")
        if not isinstance(observed, str):
            continue
        try:
            observed_day = date.fromisoformat(observed)
        except ValueError:
            continue
        if observed != observed_day.isoformat() or observed_day > end:
            continue
        identity = (url.strip(), device, metric.strip().casefold())
        accuracy = row.get("accuracy")
        value = _value(row.get("value"))
        period = collection_period(row.get("start"), row.get("end"))
        if (
            row.get("source") == "crux"
            and accuracy == PERIOD_ACCURACY
            and period is not None
            and value is not None
        ):
            periods.setdefault(identity, {})[period] = value
        if observed_day < start:
            continue
        candidate: dict[str, Any] = {
            "url": identity[0],
            "device": device,
            "metric": metric.strip(),
            "p75": row.get("value"),
            "date": observed,
        }
        if row.get("source") == "crux":
            if accuracy == PERIOD_ACCURACY and period is not None:
                candidate["_period"] = period
            elif isinstance(accuracy, str) and accuracy.startswith(MIRROR_PREFIX):
                parts = accuracy.removeprefix(MIRROR_PREFIX).split(":")
                if len(parts) == 2:
                    candidate["_period"] = collection_period(*parts)
        previous = latest.get(identity)
        if previous is None or observed >= previous[0]:
            latest[identity] = (observed, candidate)

    pairs: dict[tuple[str, str, str], tuple[dict[str, Any], tuple[str, str, str, str], float]] = {}
    counts: dict[tuple[str, str, str], Counter[tuple[str, str, str, str]]] = {}
    for identity, (_, candidate) in latest.items():
        current = candidate.pop("_period", None)
        history = periods.get(identity, {})
        if current is None or current not in history or history[current] != candidate["p75"]:
            continue
        if current[1] > candidate["date"]:
            continue
        eligible = [period for period in history if period[1] < current[0]]
        if not eligible:
            continue
        baseline = max(eligible, key=lambda period: (period[1], period[0]))
        cohort = (*current, *baseline)
        group = (normalize_template(identity[0]), identity[1], identity[2])
        counts.setdefault(group, Counter())[cohort] += 1
        pairs[identity] = (candidate, cohort, history[baseline])

    for identity, (candidate, cohort, value) in pairs.items():
        group = (normalize_template(identity[0]), identity[1], identity[2])
        # Prefer the largest cohort; on ties choose the newest exact periods.
        chosen = max(counts[group], key=lambda period: (counts[group][period], period))
        if chosen != cohort:
            continue
        candidate["previous_p75"] = value
        candidate["comparison_period"] = {
            "current_start": cohort[0],
            "current_end": cohort[1],
            "previous_start": cohort[2],
            "previous_end": cohort[3],
            "overlap_days": 0,
            "source": "crux",
        }
    return sorted(
        (candidate for _, candidate in latest.values()),
        key=lambda item: (item["url"], item["device"], item["metric"]),
    )
