"""Experimental monotone CTR, observed page competition and seasonal alerts."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, timedelta
from statistics import median
from typing import Any

from lv24_seo.analysis.decay import _invalid, _period
from lv24_seo.analysis.opportunities import _expected_ctr
from lv24_seo.analysis.statistical_evidence import provenance, validate_pair
from lv24_seo.core.envelope import partial

BINS = (1, 2, 3, 4, 5, 10, 20, 1_000_000)
PRIOR = 200
MIN_BIN = 500
MIN_HOLDOUT = 1000


def _bin(position: float) -> int:
    return next(i for i, upper in enumerate(BINS) if position <= upper)


def _curve(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts = [[0, 0] for _ in BINS]
    for row in rows:
        if row["position"] is not None:
            c = counts[_bin(row["position"])]
            c[0] += row["clicks"]
            c[1] += row["impressions"]
    blocks: list[tuple[list[int], float, int]] = []
    for i, (clicks, n) in enumerate(counts):
        blocks.append(([i], clicks + PRIOR * _expected_ctr(BINS[i]), n + PRIOR))
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] < blocks[-1][1] / blocks[-1][2]:
            right, left = blocks.pop(), blocks.pop()
            blocks.append((left[0] + right[0], left[1] + right[1], left[2] + right[2]))
    values: dict[int, tuple[float, int, int]] = {}
    for members, successes, n in blocks:
        rate = successes / n
        for i in members:
            values[i] = (rate, sum(counts[j][1] for j in members), len(members))
    return [
        {
            "upper_position": upper,
            "observed_clicks": counts[i][0],
            "observed_impressions": counts[i][1],
            "static_ctr": _expected_ctr(upper),
            "adaptive_ctr": values[i][0],
            "reference_ctr": values[i][0] if counts[i][1] >= MIN_BIN else _expected_ctr(upper),
            "pooled_impressions": values[i][1],
            "pooled_bins": values[i][2],
            "supported": counts[i][1] >= MIN_BIN,
        }
        for i, upper in enumerate(BINS)
    ]


def _brier(clicks: int, n: int, p: float) -> float:
    return clicks * (1 - p) ** 2 + (n - clicks) * p**2


def _wilson(clicks: int, n: int) -> list[float]:
    z = 1.959963984540054
    p = clicks / n
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    width = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0.0, center - width), min(1.0, center + width)]


def query_statistics(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    limit: int = 100,
    strict: bool = False,
) -> dict[str, Any]:
    """Train on previous period only; evaluate on later observed rows."""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise _invalid("invalid statistical result limit")
    old, new = validate_pair(previous, current, dimensions=["page", "query"], aggregation="byPage")
    curve = _curve(old)
    scores = [0.0, 0.0]
    n = 0
    unscored = 0
    opportunities = []
    old_keys = {(r["query"], r["page"]) for r in old}
    new_keys = {(r["query"], r["page"]) for r in new}
    for r in new:
        position, impressions, clicks = r["position"], r["impressions"], r["clicks"]
        if position is None or impressions == 0:
            unscored += impressions
            continue
        band = curve[_bin(position)]
        if not band["supported"]:
            unscored += impressions
            continue
        static, adaptive = band["static_ctr"], band["adaptive_ctr"]
        scores[0] += _brier(clicks, impressions, static)
        scores[1] += _brier(clicks, impressions, adaptive)
        n += impressions
        if impressions < 100:
            continue
        interval = _wilson(clicks, impressions)
        if adaptive > interval[1]:
            opportunities.append(
                {
                    **r,
                    "observed_ctr": clicks / impressions,
                    "observed_ctr_wilson95": interval,
                    "reference_ctr": adaptive,
                    "modeled_gap_clicks": max(0.0, impressions * adaptive - clicks),
                }
            )
    opportunities.sort(key=lambda r: (-r["modeled_gap_clicks"], r["query"], r["page"]))
    groups: list[dict[str, dict[str, int]]] = []
    for rows in (old, new):
        group: dict[str, dict[str, int]] = defaultdict(dict)
        for r in rows:
            group[r["query"]][r["page"]] = r["impressions"]
        groups.append(group)
    competition: list[dict[str, Any]] = []
    for query, pages in groups[1].items():
        positive = {p: n for p, n in pages.items() if n > 0}
        if len(positive) < 2:
            continue
        ordered = sorted(positive, key=lambda p: (-positive[p], p))
        total = sum(positive.values())
        if total < 100 or positive[ordered[1]] / total < 0.2:
            continue
        prior = groups[0].get(query, {})
        same = set(prior) == set(pages) and sum(prior.values()) > 0
        prior_max = max(prior.values(), default=0)
        old_leaders = [p for p in prior if prior[p] == prior_max] if same else []
        leaders = [p for p in positive if positive[p] == positive[ordered[0]]]
        switch = old_leaders[0] != leaders[0] if len(old_leaders) == len(leaders) == 1 else None
        competition.append(
            {
                "query": query,
                "observed_page_count": len(positive),
                "observed_page_impressions": total,
                "same_observed_page_set": same,
                "observed_leader_changed": switch,
                "top_pages": [
                    {"page": p, "impressions": positive[p], "observed_share": positive[p] / total}
                    for p in ordered[:10]
                ],
                "omitted_pages": max(0, len(ordered) - 10),
            }
        )
    competition.sort(key=lambda r: (-r["observed_page_impressions"], r["query"]))
    supported = sum(b["supported"] for b in curve)
    truncated = (
        previous["coverage"] == "truncated"
        or current["coverage"] == "truncated"
        or old_keys != new_keys
        or len(opportunities) > limit
        or len(competition) > limit
        or any(r["omitted_pages"] for r in competition)
        or n < MIN_HOLDOUT
        or supported < 3
        or unscored > 0
    )
    return partial(
        {
            "profile": "experimental_query_statistics_v1",
            "dataset_id": current["dataset_id"],
            "training": provenance(previous),
            "holdout": provenance(current),
            "curve": curve,
            "evaluation": {
                "heldout_impressions": n,
                "unscored_holdout_impressions": unscored,
                "supported_bins": supported,
                "static_brier": scores[0] / n if n else None,
                "adaptive_brier": scores[1] / n if n else None,
                "adaptive_lower_brier": scores[1] < scores[0]
                if n >= MIN_HOLDOUT and supported >= 3
                else None,
                "promotion_authorized": False,
            },
            "counts": {
                "matched": len(old_keys & new_keys),
                "previous_only": len(old_keys - new_keys),
                "current_only": len(new_keys - old_keys),
                "gap_candidates": len(opportunities),
                "competition_candidates": len(competition),
            },
            "ctr_gap_candidates": opportunities[:limit],
            "page_competition": competition[:limit],
        },
        meta={"complete": False, "truncated": truncated, "request_count": 0, "limit": limit},
        limitations=[
            "Experimental one-period fit: 200 prior impressions/bin and monotone pooling.",
            "Score supported bins (500 training impressions), same holdout for both models.",
            "Wilson intervals assume independent impressions; not calibrated forecasts.",
            "Shares use observed page impressions; multi-page visibility is not proof of harm.",
            "GSC top-row/privacy limits; absent keys unknown; no causal claims or promotion.",
            "Gap estimates overlap other opportunity types; do not sum them.",
        ],
        strict=strict,
    )


def daily_anomalies(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """Frozen four-week weekday baseline and seven-day holdout, never impute gaps."""
    old, new = validate_pair(
        previous, current, dimensions=["date"], aggregation="byProperty", equal_windows=False
    )
    ps, pe = _period(previous)
    cs, ce = _period(current)
    if (pe - ps).days != 27 or (ce - cs).days != 6:
        raise _invalid("daily anomaly report requires 28 training days and 7 holdout days")
    history = {date.fromisoformat(r["date"]): r for r in old}
    observed = {date.fromisoformat(r["date"]): r for r in new}
    results = []
    for offset in range(7):
        day = cs + timedelta(days=offset)
        baseline = [history.get(day - timedelta(days=7 * k)) for k in range(1, 5)]
        r = observed.get(day)
        for metric in ("clicks", "impressions"):
            if (
                r is None
                or any(x is None for x in baseline)
                or previous["coverage"] == "truncated"
                or current["coverage"] == "truncated"
            ):
                results.append({"date": day.isoformat(), "metric": metric, "state": "unknown"})
                continue
            values = [x[metric] for x in baseline if x is not None]
            center = median(values)
            mad = median(abs(x - center) for x in values)
            threshold = max(10.0, 0.3 * center, 4 * 1.4826 * mad)
            delta = r[metric] - center
            state = (
                "low_volume"
                if center < 20
                else "alert"
                if abs(delta) >= threshold
                else "within_threshold"
            )
            results.append(
                {
                    "date": day.isoformat(),
                    "metric": metric,
                    "state": state,
                    "observed": r[metric],
                    "weekday_median": center,
                    "mad": mad,
                    "threshold": threshold,
                    "delta": delta,
                }
            )
    return partial(
        {
            "profile": "weekday_mad_experimental_v1",
            "dataset_id": current["dataset_id"],
            "training": provenance(previous),
            "holdout": provenance(current),
            "observations": results,
            "alerts": sum(r["state"] == "alert" for r in results),
        },
        meta={
            "complete": False,
            "truncated": any(r["state"] in {"unknown", "low_volume"} for r in results),
            "request_count": 0,
        },
        limitations=[
            "Four same-weekday observations; fixed median/MAD heuristic, not calibrated.",
            "Threshold max(10,30% of median,4 scaled MAD); median below 20 excluded.",
            "Missing days and capped collections remain unknown; no cause inferred.",
        ],
        strict=strict,
    )
