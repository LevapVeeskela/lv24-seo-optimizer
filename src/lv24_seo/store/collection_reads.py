"""Bounded read-only access to immutable GSC evidence in an existing database."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from lv24_seo.core.errors import INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError

MAX_COLLECTION_BYTES = 32 * 1024 * 1024
_ID = re.compile(r"[a-f0-9]{64}")


def read_collection_pair(
    db_path: Path, previous_id: str, current_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One read transaction; no creation, migration, or provider activity."""
    if not _ID.fullmatch(previous_id) or not _ID.fullmatch(current_id) or previous_id == current_id:
        raise SeoError(code=INVALID_INPUT, message="expected two distinct collection SHA-256 IDs")
    if not db_path.is_file():
        raise SeoError(code=INVALID_INPUT, message="workspace evidence database unavailable")
    try:
        with closing(
            sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            results = []
            for collection_id in (previous_id, current_id):
                # Bound serialized material before loading it into Python.
                size = conn.execute(
                    """
                    SELECT length(CAST(c.rows_json AS BLOB))
                         + length(CAST(c.metadata_json AS BLOB))
                         + length(CAST(d.identity_json AS BLOB))
                    FROM gsc_collections c JOIN gsc_datasets d USING (dataset_id)
                    WHERE collection_id = ?
                    """,
                    (collection_id,),
                ).fetchone()
                if size is None:
                    raise SeoError(code=INVALID_INPUT, message="GSC collection not found")
                if size[0] is None or size[0] > MAX_COLLECTION_BYTES:
                    raise SeoError(code=INVALID_INPUT, message="GSC collection exceeds read limit")
                row = conn.execute(
                    """
                    SELECT c.*, d.identity_json
                    FROM gsc_collections c JOIN gsc_datasets d USING (dataset_id)
                    WHERE collection_id = ?
                    """,
                    (collection_id,),
                ).fetchone()
                if row is None:
                    raise SeoError(code=INVALID_INPUT, message="GSC collection not found")
                result = dict(row)
                for name in ("identity", "metadata", "rows"):
                    result[name] = json.loads(result.pop(name + "_json"))
                results.append(result)
            conn.rollback()
            return results[0], results[1]
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot read GSC collection evidence"
        ) from exc


def list_page_collection_metadata(
    db_path: Path,
    *,
    limit: int = 100,
    offset: int = 0,
    strict: bool = False,
    profile: str = "page",
) -> dict[str, Any]:
    """List stored final GSC candidates, without loading metric rows.

    Metadata is a discovery hint, not evidence validation. The comparison command
    independently checks full fingerprints, metrics, row caps and date windows.
    """
    from lv24_seo.core.envelope import partial

    if not 1 <= limit <= 500 or not 0 <= offset <= 1_000_000:
        raise SeoError(code=INVALID_INPUT, message="invalid collection catalog pagination")
    if not db_path.is_file():
        raise SeoError(code=INVALID_INPUT, message="workspace evidence database unavailable")

    profiles = {
        "page": ('["page"]', "window", "byPage"),
        "query-page": ('["page","query"]', "window", "byPage"),
        "daily": ('["date"]', "day", "byProperty"),
    }
    if profile not in profiles:
        raise SeoError(code=INVALID_INPUT, message="unknown collection catalog profile")
    dimensions, granularity, aggregation = profiles[profile]
    params = (dimensions, granularity, aggregation, aggregation)
    scope = """
        FROM gsc_collections c JOIN gsc_datasets d USING (dataset_id)
        WHERE json_extract(d.identity_json, '$.identity_version') = 1
          AND json_extract(d.identity_json, '$.provider') = 'gsc'
          AND json_extract(d.identity_json, '$.dimensions') = ?
          AND json_extract(d.identity_json, '$.granularity') = ?
          AND json_extract(d.identity_json, '$.time_basis') = 'gsc_provider_reported'
          AND json_extract(d.identity_json, '$.data_state') = 'final'
          AND json_extract(c.metadata_json, '$.response_aggregation') = ?
          AND (json_type(c.metadata_json, '$.sampled') IS NULL
               OR json_type(c.metadata_json, '$.sampled') IN ('null', 'false'))
          AND (json_type(c.metadata_json, '$.responseAggregationType') IS NULL
               OR json_extract(c.metadata_json, '$.responseAggregationType') = ?)
    """
    try:
        with closing(
            sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            total = int(conn.execute("SELECT count(*) " + scope, params).fetchone()[0])
            rows = conn.execute(
                """
                SELECT c.collection_id, c.dataset_id, c.start, c."end", c.fetched_at,
                       c.coverage,
                       json_extract(c.metadata_json, '$.row_cap') AS row_cap,
                       json_extract(c.metadata_json, '$.observed_count') AS observed_count
                """
                + scope
                + " ORDER BY c.fetched_at DESC, c.collection_id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = [dict(row) for row in rows]
            for item in items:
                if (
                    not all(
                        isinstance(item[k], str) and _ID.fullmatch(item[k])
                        for k in ("collection_id", "dataset_id")
                    )
                    or not all(
                        isinstance(item[k], str) and len(item[k]) <= 64
                        for k in ("start", "end", "fetched_at")
                    )
                    or item["coverage"] not in ("provider_limited", "truncated")
                    or type(item["row_cap"]) is not int
                    or not 1 <= item["row_cap"] <= 50_000
                    or type(item["observed_count"]) is not int
                    or not 0 <= item["observed_count"] <= item["row_cap"]
                ):
                    raise ValueError("invalid catalog metadata")
            conn.rollback()
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot read GSC collection catalog"
        ) from exc

    truncated = offset + len(items) < total
    return partial(
        {"collections": items, "offset": offset},
        meta={
            "source": "stored_gsc_collections",
            "total": total,
            "limit": limit,
            "truncated": truncated,
            "complete": False,
            "data_age_days": None,
        },
        limitations=[
            "Catalog lists stored metadata candidates across the configured workspace, "
            "not all provider observations.",
            "Eligibility is provisional; full collection fingerprints and pair compatibility "
            "are checked by the selected analysis command.",
            "Provider-limited coverage and truncated collections do not establish "
            "complete search traffic.",
        ],
        strict=strict,
    )
