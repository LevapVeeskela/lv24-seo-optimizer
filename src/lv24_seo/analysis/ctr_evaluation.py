"""Fixed chronological screening of the experimental CTR reference.

This is descriptive out-of-sample evaluation, never a deployment gate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.statistical_evidence import provenance, validate_collection
from lv24_seo.analysis.statistical_reports import MIN_HOLDOUT, _bin, _brier, _curve
from lv24_seo.core.envelope import partial
from lv24_seo.store.collection_reads import MAX_SERIES_COLLECTIONS, MIN_SERIES_COLLECTIONS

MIN_COVERAGE = 0.8
MIN_WIN_FRACTION = 0.75
MIN_RELATIVE_GAIN = 0.01
MIN_BINS = 3


def ctr_walk_forward(
    collections: Sequence[Mapping[str, Any]],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """Fit on each immediately preceding window, score each next window once."""
    if not MIN_SERIES_COLLECTIONS <= len(collections) <= MAX_SERIES_COLLECTIONS:
        raise _invalid("require 5..13 collections in chronological order")
    ids = [c.get("collection_id") for c in collections]
    if not all(isinstance(item, str) for item in ids) or len(set(ids)) != len(ids):
        raise _invalid("collection IDs must be distinct")
    folds: list[dict[str, Any]] = []
    total_n = 0
    total_scores = [0.0, 0.0]
    dataset = collections[0].get("dataset_id")
    prior_rows, prior_period = validate_collection(
        collections[0],
        dimensions=["page", "query"],
        aggregation="byPage",
    )
    cap = collections[0]["metadata"]["row_cap"]
    for i, collection in enumerate(collections[1:], 1):
        rows, period = validate_collection(
            collection,
            dimensions=["page", "query"],
            aggregation="byPage",
        )
        if (
            collection["dataset_id"] != dataset
            or collection["metadata"]["row_cap"] != cap
            or (period[0] - prior_period[1]).days != 1
            or period[1] - period[0] != prior_period[1] - prior_period[0]
        ):
            raise _invalid("series must share context, row cap and equal adjacent windows")
        curve = _curve(prior_rows)
        scores = [0.0, 0.0]
        n, unscored = 0, 0
        used_bins: set[int] = set()
        for row in rows:
            impressions = row["impressions"]
            position = row["position"]
            if not impressions:
                continue
            if position is None or not curve[_bin(position)]["supported"]:
                unscored += impressions
                continue
            band_index = _bin(position)
            band = curve[band_index]
            used_bins.add(band_index)
            n += impressions
            scores[0] += _brier(row["clicks"], impressions, band["static_ctr"])
            scores[1] += _brier(row["clicks"], impressions, band["adaptive_ctr"])
        coverage = n / (n + unscored) if n + unscored else 0.0
        reasons = []
        if collection["coverage"] == "truncated" or collections[i - 1]["coverage"] == "truncated":
            reasons.append("capped_collection")
        if n < MIN_HOLDOUT:
            reasons.append("insufficient_holdout_impressions")
        if len(used_bins) < MIN_BINS:
            reasons.append("insufficient_scored_bins")
        if coverage < MIN_COVERAGE:
            reasons.append("insufficient_scored_coverage")
        static, adaptive = (s / n if n else None for s in scores)
        folds.append(
            {
                "fold": i,
                "training": provenance(collections[i - 1]),
                "holdout": provenance(collection),
                "scored_impressions": n,
                "unscored_impressions": unscored,
                "scored_fraction": coverage,
                "scored_bins": len(used_bins),
                "static_brier": static,
                "adaptive_brier": adaptive,
                "adaptive_lower_brier": scores[1] < scores[0] if not reasons else None,
                "eligible": not reasons,
                "limitations": reasons,
            }
        )
        if not reasons:
            total_n += n
            total_scores[0] += scores[0]
            total_scores[1] += scores[1]
        prior_rows, prior_period = rows, period

    eligible = sum(f["eligible"] for f in folds)
    wins = sum(f["adaptive_lower_brier"] is True for f in folds)
    gain = (total_scores[0] - total_scores[1]) / total_scores[0] if total_scores[0] > 0 else None
    all_eligible = eligible == len(folds)
    win_fraction = wins / eligible if eligible else None
    passes = (
        bool(
            win_fraction is not None
            and win_fraction >= MIN_WIN_FRACTION
            and gain is not None
            and gain >= MIN_RELATIVE_GAIN
        )
        if all_eligible
        else None
    )
    return partial(
        {
            "profile": "ctr_walk_forward_screen_v1",
            "dataset_id": dataset,
            "thresholds": {
                "minimum_scored_impressions": MIN_HOLDOUT,
                "minimum_scored_bins": MIN_BINS,
                "minimum_scored_fraction": MIN_COVERAGE,
                "minimum_win_fraction": MIN_WIN_FRACTION,
                "minimum_relative_brier_gain": MIN_RELATIVE_GAIN,
            },
            "folds": folds,
            "evaluation": {
                "fold_count": len(folds),
                "eligible_folds": eligible,
                "wins": wins,
                "eligible_scored_impressions": total_n,
                "win_fraction": win_fraction,
                "static_brier": total_scores[0] / total_n if total_n else None,
                "adaptive_brier": total_scores[1] / total_n if total_n else None,
                "relative_brier_gain": gain,
                "screen_pass": passes,
                "promotion_authorized": False,
            },
        },
        meta={"complete": False, "truncated": not all_eligible, "request_count": 0},
        limitations=[
            "Fixed adjacent one-window training and nonoverlapping holdout folds.",
            "All folds must qualify for the screen; no tuning on holdout or dropped failures.",
            "GSC provider-limited data and temporal dependence; no statistical significance claim.",
            "Screen thresholds are provisional engineering criteria, not calibrated guarantees.",
            "Even a passed screen does not authorize promotion; static default remains unchanged.",
        ],
        strict=strict,
    )
