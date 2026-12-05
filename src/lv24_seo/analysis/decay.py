"""Matched page-level decline from two immutable final GSC observations.

This is observed traffic decline, not a causal diagnosis of content decay.
Missing rows, query rollups and cross-dataset comparisons are never used.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.store.repositories import content_hash

MAX_ROWS = 50_000
MAX_COUNT = 2**53 - 1


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid("page metrics must be nonnegative integer counts")
    if not 0 <= value <= MAX_COUNT or int(value) != value:
        raise _invalid("page metrics must be finite nonnegative integer counts")
    return int(value)


def _period(value: Mapping[str, Any]) -> tuple[date, date]:
    try:
        start, end = date.fromisoformat(value["start"]), date.fromisoformat(value["end"])
        if start.isoformat() != value["start"] or end.isoformat() != value["end"] or start > end:
            raise ValueError("invalid period")
        return start, end
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid("collection has invalid date window") from exc


def _validate(
    collection: Mapping[str, Any],
) -> tuple[dict[str, tuple[int, int]], dict[str, Any]]:
    identity, metadata, rows = (
        collection.get("identity"),
        collection.get("metadata"),
        collection.get("rows"),
    )
    if (
        not isinstance(identity, dict)
        or not isinstance(metadata, dict)
        or not isinstance(rows, list)
    ):
        raise _invalid("invalid collection evidence")
    if (
        identity.get("identity_version") != 1
        or identity.get("provider") != "gsc"
        or identity.get("dimensions") != ["page"]
        or identity.get("granularity") != "window"
        or identity.get("time_basis") != "gsc_provider_reported"
        or identity.get("data_state") != "final"
        or not isinstance(identity.get("property_id"), str)
        or not identity["property_id"]
        or metadata.get("response_aggregation") != "byPage"
        or (metadata.get("sampled") is not None and metadata.get("sampled") is not False)
        or metadata.get("responseAggregationType", "byPage") != "byPage"
    ):
        raise _invalid("require final page-only GSC collections with observed byPage aggregation")
    cap = _count(metadata.get("row_cap"))
    if (
        not 1 <= cap <= MAX_ROWS
        or len(rows) > cap
        or _count(metadata.get("observed_count")) != len(rows)
    ):
        raise _invalid("invalid row cap or observed count")
    truncated = metadata.get("truncated")
    if not isinstance(truncated, bool) or collection.get("coverage") != (
        "truncated" if truncated else "provider_limited"
    ):
        raise _invalid("collection coverage is inconsistent")
    if len(rows) == cap and not truncated:
        raise _invalid("a collection at its row cap must be marked truncated")
    if collection.get("fetched_at") != str(metadata.get("fetched_at") or ""):
        raise _invalid("collection fetch timestamp differs from hashed metadata")
    try:
        dataset = content_hash(identity)
        fingerprint = content_hash(
            {
                "dataset_id": dataset,
                "start": collection["start"],
                "end": collection["end"],
                "metadata": metadata,
                "rows": rows,
            }
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise _invalid("collection fingerprint cannot be verified") from exc
    if collection.get("dataset_id") != dataset or collection.get("collection_id") != fingerprint:
        raise _invalid("collection fingerprint mismatch")
    indexed: dict[str, tuple[int, int]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("page"), str):
            raise _invalid("invalid page row")
        page = row["page"]
        try:
            parts = urlsplit(page)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username is not None
                or parts.password is not None
                or any(c.isspace() or ord(c) < 32 for c in page)
            ):
                raise ValueError("invalid URL")
        except ValueError as exc:
            raise _invalid("invalid observed page URL") from exc
        if page in indexed:
            raise _invalid("duplicate page key; cannot safely aggregate")
        clicks, impressions = _count(row.get("clicks")), _count(row.get("impressions"))
        if clicks > impressions:
            raise _invalid("clicks exceed impressions")
        indexed[page] = clicks, impressions
    return indexed, metadata


def compare_page_collections(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    min_drop_pct: float = 20.0,
    min_previous_clicks: int = 10,
    min_previous_impressions: int = 100,
    limit: int = 100,
    strict: bool = False,
) -> dict[str, Any]:
    """Compare exact matched keys with explicit coverage and period gates."""
    if (
        isinstance(min_drop_pct, bool)
        or not math.isfinite(min_drop_pct)
        or not 0 < min_drop_pct <= 100
        or _count(min_previous_clicks) < 1
        or _count(min_previous_impressions) < 1
        or not 1 <= _count(limit) <= 500
    ):
        raise _invalid("invalid decline thresholds or result limit")
    old, old_meta = _validate(previous)
    new, new_meta = _validate(current)
    if (
        previous["dataset_id"] != current["dataset_id"]
        or old_meta["row_cap"] != new_meta["row_cap"]
    ):
        raise _invalid("dataset identity and row cap must match")
    pstart, pend = _period(previous)
    cstart, cend = _period(current)
    if (cstart - pend).days != 1 or pend - pstart != cend - cstart:
        raise _invalid("require adjacent, equal-length non-overlapping date windows")
    candidates: list[dict[str, Any]] = []
    matched = old.keys() & new.keys()
    for page in matched:
        prior_clicks, prior_impressions = old[page]
        clicks, impressions = new[page]
        if prior_clicks < min_previous_clicks or prior_impressions < min_previous_impressions:
            continue
        lost = prior_clicks - clicks
        if lost <= 0 or lost * 100 < min_drop_pct * prior_clicks:
            continue
        candidates.append(
            {
                "page": page,
                "previous_clicks": prior_clicks,
                "current_clicks": clicks,
                "lost_clicks": lost,
                "click_drop_pct": round(lost * 100 / prior_clicks, 4),
                "previous_impressions": prior_impressions,
                "current_impressions": impressions,
            }
        )
    candidates.sort(key=lambda row: (-row["lost_clicks"], -row["click_drop_pct"], row["page"]))
    previous_only, current_only = len(old.keys() - new.keys()), len(new.keys() - old.keys())
    truncated = bool(
        old_meta["truncated"]
        or new_meta["truncated"]
        or previous_only
        or current_only
        or len(candidates) > limit
    )
    return partial(
        {
            "dataset_id": current["dataset_id"],
            "previous": {
                "collection_id": previous["collection_id"],
                "start": previous["start"],
                "end": previous["end"],
                "fetched_at": previous.get("fetched_at"),
                "coverage": previous["coverage"],
            },
            "current": {
                "collection_id": current["collection_id"],
                "start": current["start"],
                "end": current["end"],
                "fetched_at": current.get("fetched_at"),
                "coverage": current["coverage"],
            },
            "counts": {
                "matched": len(matched),
                "previous_only": previous_only,
                "current_only": current_only,
            },
            "thresholds": {
                "min_drop_pct": min_drop_pct,
                "min_previous_clicks": min_previous_clicks,
                "min_previous_impressions": min_previous_impressions,
            },
            "declining_pages": candidates[:limit],
        },
        meta={
            "total": len(candidates),
            "limit": limit,
            "truncated": truncated,
            "complete": False,
            "data_age_days": None,
            "source": "stored_gsc_collections",
        },
        limitations=[
            "GSC observations are provider-limited even below the requested cap.",
            "Only exact matched page rows; absent rows are unknown, not zero.",
            "Equal adjacent windows do not control for seasonality, ranking or demand changes.",
            "Strict mode flags cap, unmatched keys or output truncation, not full-site coverage.",
        ],
        strict=strict,
    )
