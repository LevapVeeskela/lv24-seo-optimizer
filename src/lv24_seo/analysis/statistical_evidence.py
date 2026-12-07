"""Validated stored GSC evidence for experimental statistical reports."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from typing import Any, cast
from urllib.parse import urlsplit

from lv24_seo.analysis.decay import MAX_ROWS, _count, _invalid, _period
from lv24_seo.store.repositories import content_hash


def validate_collection(
    collection: Mapping[str, Any],
    *,
    dimensions: list[str],
    aggregation: str,
) -> tuple[list[dict[str, Any]], tuple[date, date]]:
    identity, meta, rows = (collection.get(key) for key in ("identity", "metadata", "rows"))
    if not isinstance(identity, dict) or not isinstance(meta, dict) or not isinstance(rows, list):
        raise _invalid("invalid statistical collection evidence")
    if (
        identity.get("identity_version") != 1
        or identity.get("provider") != "gsc"
        or identity.get("dimensions") != dimensions
        or identity.get("granularity") != ("day" if dimensions == ["date"] else "window")
        or identity.get("time_basis") != "gsc_provider_reported"
        or identity.get("data_state") != "final"
        or not isinstance(identity.get("property_id"), str)
        or not identity["property_id"]
        or meta.get("response_aggregation") != aggregation
        or meta.get("responseAggregationType", aggregation) != aggregation
    ):
        raise _invalid(
            "require final GSC collection with matching observed aggregation and dimensions"
        )
    if meta.get("sampled") is not None and meta["sampled"] is not False:
        raise _invalid("sampled collection cannot be compared")
    cap = _count(meta.get("row_cap"))
    truncated = meta.get("truncated")
    if (
        not 1 <= cap <= MAX_ROWS
        or len(rows) > cap
        or _count(meta.get("observed_count")) != len(rows)
        or type(truncated) is not bool
        or (len(rows) == cap and not truncated)
        or collection.get("coverage") != ("truncated" if truncated else "provider_limited")
        or collection.get("fetched_at") != str(meta.get("fetched_at") or "")
    ):
        raise _invalid("inconsistent collection coverage")
    period = _period(collection)
    try:
        dataset = content_hash(identity)
        digest = content_hash(
            {
                "dataset_id": dataset,
                "start": collection["start"],
                "end": collection["end"],
                "metadata": meta,
                "rows": rows,
            }
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise _invalid("invalid collection fingerprint") from exc
    if collection.get("dataset_id") != dataset or collection.get("collection_id") != digest:
        raise _invalid("collection fingerprint mismatch")
    indexed = []
    seen: set[tuple[str, ...]] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise _invalid("invalid statistical row")
        keys = tuple(row.get(key) for key in dimensions)
        if not all(isinstance(key, str) and key and len(key) <= 4096 for key in keys):
            raise _invalid("invalid statistical dimension")
        if keys in seen:
            raise _invalid("duplicate statistical key")
        seen.add(cast(tuple[str, ...], keys))
        if "page" in dimensions:
            page = row["page"]
            try:
                parts = urlsplit(page)
                if (
                    parts.scheme not in {"http", "https"}
                    or not parts.hostname
                    or parts.username is not None
                    or parts.password is not None
                    or parts.fragment
                    or any(c.isspace() or ord(c) < 32 for c in page)
                ):
                    raise ValueError("page")
                _ = parts.port
            except ValueError as exc:
                raise _invalid("invalid statistical page URL") from exc
        if "date" in dimensions:
            try:
                day = date.fromisoformat(row["date"])
                if day.isoformat() != row["date"] or not period[0] <= day <= period[1]:
                    raise ValueError("day")
            except ValueError as exc:
                raise _invalid("invalid statistical date") from exc
        clicks, impressions = _count(row.get("clicks")), _count(row.get("impressions"))
        if clicks > impressions:
            raise _invalid("clicks exceed impressions")
        item = {key: row[key] for key in dimensions}
        item.update(clicks=clicks, impressions=impressions)
        if "page" in dimensions:
            position = row.get("position")
            if position is None:
                item["position"] = None
            elif (
                isinstance(position, bool)
                or not isinstance(position, (int, float))
                or not math.isfinite(position)
                or not 1 <= position <= 1_000_000
            ):
                raise _invalid("invalid average position")
            else:
                item["position"] = float(position)
        indexed.append(item)
    return indexed, period


def validate_pair(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    dimensions: list[str],
    aggregation: str,
    equal_windows: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    old, (ps, pe) = validate_collection(previous, dimensions=dimensions, aggregation=aggregation)
    new, (cs, ce) = validate_collection(current, dimensions=dimensions, aggregation=aggregation)
    if (
        previous["dataset_id"] != current["dataset_id"]
        or previous["metadata"]["row_cap"] != current["metadata"]["row_cap"]
    ):
        raise _invalid("dataset identity and row cap must match")
    if (cs - pe).days != 1 or (equal_windows and pe - ps != ce - cs):
        raise _invalid("require adjacent non-overlapping date windows of the requested lengths")
    return old, new


def provenance(collection: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: collection[key]
        for key in (
            "collection_id",
            "start",
            "end",
            "coverage",
            "fetched_at",
        )
    }
