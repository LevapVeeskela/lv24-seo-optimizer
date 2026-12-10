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
    history_windows: int = 1,
) -> dict[str, Any]:
    """Fit on each immediately preceding window, score each next window once."""
    if not MIN_SERIES_COLLECTIONS <= len(collections) <= MAX_SERIES_COLLECTIONS:
        raise _invalid("require 5..13 collections in chronological order")
    if type(history_windows) is not int or not 1 <= history_windows <= 4:
        raise _invalid("history windows must be 1..4")
    if len(collections) < history_windows + 4:
        raise _invalid("require at least four holdout folds after training history")
    ids = [c.get("collection_id") for c in collections]
    if not all(isinstance(item, str) for item in ids) or len(set(ids)) != len(ids):
        raise _invalid("collection IDs must be distinct")
    folds: list[dict[str, Any]] = []
    total_n = 0
    total_scores = [0.0, 0.0, 0.0]
    dataset = collections[0].get("dataset_id")
    prior_rows, prior_period = validate_collection(
        collections[0],
        dimensions=["page", "query"],
        aggregation="byPage",
    )
    history = [prior_rows]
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
        if i < history_windows:
            history.append(rows)
            prior_rows, prior_period = rows, period
            continue
        curve = _curve(prior_rows)
        pooled = (
            _curve([row for window in history for row in window]) if history_windows > 1 else None
        )
        scores = [0.0, 0.0, 0.0]
        additional_supported = 0
        n, unscored = 0, 0
        used_bins: set[int] = set()
        for row in rows:
            impressions = row["impressions"]
            position = row["position"]
            if not impressions:
                continue
            if position is None or not curve[_bin(position)]["supported"]:
                unscored += impressions
                if (
                    position is not None
                    and pooled is not None
                    and pooled[_bin(position)]["supported"]
                ):
                    additional_supported += impressions
                continue
            band_index = _bin(position)
            band = curve[band_index]
            used_bins.add(band_index)
            n += impressions
            scores[0] += _brier(row["clicks"], impressions, band["static_ctr"])
            scores[1] += _brier(row["clicks"], impressions, band["adaptive_ctr"])
            if pooled is not None:
                scores[2] += _brier(row["clicks"], impressions, pooled[band_index]["adaptive_ctr"])
        coverage = n / (n + unscored) if n + unscored else 0.0
        reasons = []
        if any(c["coverage"] == "truncated" for c in collections[i - history_windows : i + 1]):
            reasons.append("capped_collection")
        if n < MIN_HOLDOUT:
            reasons.append("insufficient_holdout_impressions")
        if len(used_bins) < MIN_BINS:
            reasons.append("insufficient_scored_bins")
        if coverage < MIN_COVERAGE:
            reasons.append("insufficient_scored_coverage")
        static, adaptive = (s / n if n else None for s in scores[:2])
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
                **(
                    {
                        "pooled_training": [
                            provenance(c) for c in collections[i - history_windows : i]
                        ],
                        "pooled_brier": scores[2] / n if n else None,
                        "pooled_lower_brier": scores[2] < scores[1] if not reasons else None,
                        "pooled_only_supported_impressions": additional_supported,
                    }
                    if pooled is not None
                    else {}
                ),
                "eligible": not reasons,
                "limitations": reasons,
            }
        )
        if not reasons:
            total_n += n
            total_scores[0] += scores[0]
            total_scores[1] += scores[1]
            total_scores[2] += scores[2]
        history.append(rows)
        history = history[-history_windows:]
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
    pooled_wins = sum(f.get("pooled_lower_brier") is True for f in folds)
    pooled_win_fraction = pooled_wins / eligible if eligible else None
    pooled_gain = (
        (total_scores[1] - total_scores[2]) / total_scores[1] if total_scores[1] > 0 else None
    )
    pooled_pass = (
        bool(
            pooled_win_fraction is not None
            and pooled_win_fraction >= MIN_WIN_FRACTION
            and pooled_gain is not None
            and pooled_gain >= MIN_RELATIVE_GAIN
        )
        if all_eligible
        else None
    )
    return partial(
        {
            "profile": (
                "ctr_pooled_history_screen_v1"
                if history_windows > 1
                else "ctr_walk_forward_screen_v1"
            ),
            **({"history_windows": history_windows} if history_windows > 1 else {}),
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
                **(
                    {
                        "pooled_brier": total_scores[2] / total_n if total_n else None,
                        "pooled_wins": pooled_wins,
                        "pooled_win_fraction": pooled_win_fraction,
                        "pooled_relative_brier_gain_vs_adaptive": pooled_gain,
                        "pooled_screen_pass": pooled_pass,
                    }
                    if history_windows > 1
                    else {}
                ),
            },
        },
        meta={"complete": False, "truncated": not all_eligible, "request_count": 0},
        limitations=[
            *(
                [
                    "Fixed pooled history vs single-window and static references on common rows.",
                    "Pooled-only supported impressions reported but excluded from paired scores.",
                    "Training precedes holdout; no tuning, promotion or significance claim.",
                ]
                if history_windows > 1
                else ["Fixed adjacent one-window training and nonoverlapping holdout folds."]
            ),
            "All folds must qualify for the screen; no tuning on holdout or dropped failures.",
            "GSC provider-limited data and temporal dependence; no statistical significance claim.",
            "Screen thresholds are provisional engineering criteria, not calibrated guarantees.",
            "Even a passed screen does not authorize promotion; static default remains unchanged.",
        ],
        strict=strict,
    )
