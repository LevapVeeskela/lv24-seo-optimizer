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
