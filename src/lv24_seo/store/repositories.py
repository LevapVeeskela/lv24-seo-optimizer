"""Repositories for every Wave 2 table.

Design notes
------------
* One :class:`Store` owns one connection. Methods are short, explicit SQL; there is no ORM and
  no global state, so a CLI command, an MCP tool and a test can share the class safely.
* Writes run inside ``with self.conn:`` blocks: a failing multi-statement operation rolls back
  instead of leaving a half-updated issue or snapshot.
* JSON columns are stored **canonicalised** (``sort_keys=True, separators=(",", ":")``) so the
  same payload always yields the same SHA-256 -- that is what makes ``only_on_change`` delivery
  reliable. ``list_*`` methods decode JSON columns back into Python values (``config``,
  ``detail``) instead of leaking ``config_json`` / ``detail_json`` names to callers.
* Timestamps are ISO-8601 UTC. Passing a timezone-aware ``datetime`` stores it converted to UTC;
  passing a string stores it verbatim (the caller is expected to use ISO-8601 UTC, as providers
  and report builders do). Naive datetimes are rejected: the project forbids ambiguous times.
* :meth:`Store.prune_raw` is deliberately a no-op in Wave 2. Raw gzip archives on disk and their
  retention policy land in WP2.3; implementing deletion here would silently break that work.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import sqlite3
import zlib
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import Any, Final, cast

from lv24_seo.core.quota import LocalQuotaReservation
from lv24_seo.core.timeutil import utc_now
from lv24_seo.store.db import connect, initialize
from lv24_seo.store.errors import STORE_UNAVAILABLE, StoreError, translate_sqlite_error

__all__ = [
    "INDEXING_INDEX_STATUSES",
    "INDEXING_SUBMIT_STATUSES",
    "TASK_STATES",
    "TASK_TRANSITIONS",
    "Store",
    "canonical_json",
    "content_hash",
]

JsonObject = dict[str, Any]

MAX_SNAPSHOT_BYTES = 32_000_000
_SNAPSHOT_WIRE_OVERHEAD = 65_536


def _snapshot_error(reason: str) -> StoreError:
    return StoreError(
        code=STORE_UNAVAILABLE,
        message=f"stored report snapshot {reason}",
        next_action="preserve the workspace and inspect or restore a verified snapshot backup",
        retryable=False,
    )


#: Closed submit-status set for ``indexing_state`` (schema v5).
INDEXING_SUBMIT_STATUSES: Final[tuple[str, ...]] = (
    "not_submitted",
    "accepted",
    "already_queued",
    "skipped",
    "error",
)

#: Closed index-status set. ``crawled`` means a provider confirmed a crawl, not an index.
INDEXING_INDEX_STATUSES: Final[tuple[str, ...]] = ("indexed", "not_indexed", "crawled", "unknown")

#: Closed task-state set (F2/F7). ``verified`` means a human/agent checked the fix; a later
#: observation of the same finding reopens it, which is how a regression is proven.
TASK_STATES: Final[tuple[str, ...]] = ("open", "in_progress", "verified", "dismissed")

#: Allowed moves. Same-state updates are accepted as a no-op; anything else raises ValueError.
#: ``verified`` can only leave to ``open`` (regressed) or ``dismissed`` (accepted as-is).
TASK_TRANSITIONS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "open": frozenset({"in_progress", "verified", "dismissed"}),
        "in_progress": frozenset({"open", "verified", "dismissed"}),
        "verified": frozenset({"open", "dismissed"}),
        "dismissed": frozenset({"open", "in_progress"}),
    }
)


def canonical_json(payload: object) -> str:
    """Serialise ``payload`` as compact, key-sorted, strict JSON.

    ``allow_nan=False`` keeps the output valid JSON (NaN/Infinity are not) and guarantees that
    two equal payloads produce byte-identical text, which the snapshot hash depends on.
    """
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def content_hash(payload: object) -> str:
    """SHA-256 hex digest of the canonical JSON form of ``payload``."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return utc_now().isoformat(timespec="seconds")


def _timestamp(value: datetime | str | None, *, name: str) -> str:
    if value is None:
        return _now_iso()
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be timezone-aware, got a naive datetime")
        return value.astimezone(UTC).isoformat(timespec="seconds")
    if isinstance(value, str) and value:
        return value
    raise TypeError(f"{name} must be an ISO-8601 string or an aware datetime")


def _day(value: date | str, *, name: str) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value:
        return value
    raise TypeError(f"{name} must be a YYYY-MM-DD string or a date")


def _row_to_dict(row: sqlite3.Row) -> JsonObject:
    # `.keys()` is required: iterating a Row yields values, not column names (SIM118 is wrong here).
    return {column: row[column] for column in row.keys()}  # noqa: SIM118


def _decode_json(raw: str | None) -> Any:
    return None if raw is None else json.loads(raw)


def _task_row(row: sqlite3.Row) -> JsonObject:
    item = _row_to_dict(row)
    raw_payload = cast(str | None, item.pop("payload_json"))
    item["payload"] = {} if raw_payload is None else _decode_json(raw_payload)
    return item


def _indexing_event_row(row: sqlite3.Row) -> JsonObject:
    item = _row_to_dict(row)
    raw_detail = cast(str | None, item.pop("detail_json"))
    item["detail"] = {} if raw_detail is None else _decode_json(raw_detail)
    return item


def _indexing_state_row(row: sqlite3.Row) -> JsonObject:
    item = _row_to_dict(row)
    raw_detail = cast(str | None, item.pop("detail_json"))
    item["detail"] = {} if raw_detail is None else _decode_json(raw_detail)
    return item


def _indexing_run_row(row: sqlite3.Row) -> JsonObject:
    item = _row_to_dict(row)
    for column in ("quota_before_json", "quota_after_json", "detail_json"):
        raw = cast(str | None, item.pop(column))
        item[column.removesuffix("_json")] = {} if raw is None else _decode_json(raw)
    return item


def _task_identity(
    kind: str, property_id: str, url: str, rule_id: str
) -> tuple[str, str, str, str]:
    for name, value in (
        ("kind", kind),
        ("property_id", property_id),
        ("url", url),
        ("rule_id", rule_id),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    return (kind, property_id, url, rule_id)


def _indexing_event_identity(
    provider: str, property_id: str, url: str, event: str, event_date: date | str
) -> tuple[str, str, str, str, str]:
    for name, value in (
        ("provider", provider),
        ("property_id", property_id),
        ("url", url),
        ("event", event),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    return (provider, property_id, url, event, _day(event_date, name="event_date"))


def _indexing_state_identity(provider: str, property_id: str, url: str) -> tuple[str, str, str]:
    for name, value in (("provider", provider), ("property_id", property_id), ("url", url)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    return (provider, property_id, url)


def _require_indexing_status(value: str | None, allowed: tuple[str, ...], *, name: str) -> None:
    if value is None:
        return
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}")


def _require_non_empty(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _optional_timestamp(value: datetime | str | None, *, name: str) -> str | None:
    if value is None:
        return None
    return _timestamp(value, name=name)


class Store:
    """SQLite-backed persistence for providers, metrics, crawl results and delivery state.

    The constructor opens the database (creating parent directories), applies the PRAGMAs and
    runs the idempotent schema bootstrap, so a valid ``Store`` is always ready to use::

        with Store("data/seo.db") as store:
            store.upsert_property("gsc", "sc-domain:lv24.by", "LV24")

    Use it as a context manager, or call :meth:`close` explicitly. The connection is not
    thread-safe; give each thread (or worker thread pool slot) its own ``Store``.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._closed = False
        self._batch_depth = 0
        try:
            conn = connect(path)
            try:
                initialize(conn, path=self.path)
            except BaseException:
                conn.close()
                raise
        except sqlite3.Error as exc:
            # ``connect``/``initialize`` translate their own failures; this guard covers a
            # raw error raised between them (or by a future schema step) with the real path.
            translated = translate_sqlite_error(exc, self.path)
            if translated is None:
                raise
            raise translated from exc
        self.conn: sqlite3.Connection = conn

    def __enter__(self) -> Store:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextlib.contextmanager
    def atomic(self) -> Iterator[None]:
        """Run a block of writes as one transaction (``BEGIN IMMEDIATE``).

        Related multi-write operations (a provider window sync, a crawl persist)
        must commit or roll back together: a crash mid-window must not leave a
        half-synced period behind. Nested ``atomic()`` blocks join the outer
        transaction; single writes outside ``atomic()`` keep their own commit.
        """
        if self._batch_depth > 0:
            self._batch_depth += 1
            try:
                yield
            finally:
                self._batch_depth -= 1
            return
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            translated = translate_sqlite_error(exc, self.path)
            if translated is None:
                raise
            raise translated from exc
        self._batch_depth += 1
        try:
            try:
                yield
            except BaseException:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()
        except sqlite3.Error as exc:
            translated = translate_sqlite_error(exc, self.path)
            if translated is None:
                raise
            raise translated from exc
        finally:
            self._batch_depth -= 1

    @contextlib.contextmanager
    def _write_tx(self) -> Iterator[None]:
        try:
            if self._batch_depth > 0:
                yield
            else:
                with self.conn:
                    yield
        except sqlite3.Error as exc:
            translated = translate_sqlite_error(exc, self.path)
            if translated is None:
                raise
            raise translated from exc

    def close(self) -> None:
        """Close the connection; repeated calls are no-ops."""
        if self._closed:
            return
        self.conn.close()
        self._closed = True

    # -- properties ---------------------------------------------------------------------------

    def upsert_property(
        self,
        provider: str,
        property_id: str,
        display_name: str,
        *,
        host_id: str | None = None,
        counter_id: str | None = None,
        verified: bool = True,
        config: JsonObject | None = None,
    ) -> None:
        """Insert or update one property; ``config`` replaces the stored JSON (``None`` clears)."""
        config_json = None if config is None else canonical_json(config)
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO properties (
                    provider, property_id, display_name, host_id, counter_id, verified, config_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (provider, property_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    host_id      = excluded.host_id,
                    counter_id   = excluded.counter_id,
                    verified     = excluded.verified,
                    config_json  = excluded.config_json
                """,
                (
                    provider,
                    property_id,
                    display_name,
                    host_id,
                    counter_id,
                    int(verified),
                    config_json,
                ),
            )

    def list_properties(self) -> list[JsonObject]:
        """All properties, ordered by ``(provider, property_id)``.

        ``verified`` is returned as ``bool`` and ``config`` as the decoded object (or ``None``).
        """
        rows = self.conn.execute(
            """
            SELECT provider, property_id, display_name, host_id, counter_id, verified, config_json
            FROM properties
            ORDER BY provider, property_id
            """
        ).fetchall()
        properties: list[JsonObject] = []
        for row in rows:
            item = _row_to_dict(row)
            item["verified"] = bool(item["verified"])
            item["config"] = _decode_json(cast(str | None, item.pop("config_json")))
            properties.append(item)
        return properties

    # -- daily metrics ------------------------------------------------------------------------

    def upsert_metric_daily(
        self,
        property_id: str,
        source: str,
        date: date | str,
        *,
        scope: str = "total",
        key: str = "",
        metric: str,
        value: float,
        accuracy: str | None = None,
    ) -> None:
        """Insert or overwrite one daily metric value.

        The natural key is ``(property_id, source, date, scope, key, metric)``; re-syncing the
        same day replaces the value instead of duplicating the row.
        """
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO metric_daily (
                    property_id, source, "date", "scope", "key", metric, value, accuracy
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (property_id, source, "date", "scope", "key", metric) DO UPDATE SET
                    value    = excluded.value,
                    accuracy = excluded.accuracy
                """,
                (
                    property_id,
                    source,
                    _day(date, name="date"),
                    scope,
                    key,
                    metric,
                    float(value),
                    accuracy,
                ),
            )

    def get_metric_daily(
        self,
        property_id: str,
        *,
        source: str | None = None,
        scope: str | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        include_legacy: bool = False,
    ) -> list[JsonObject]:
        """True daily rows; opt in to legacy rows whose granularity is unknown.

        Older releases dated whole-window GSC aggregates at the window end.
        Migration 2 preserves those rows with an explicit accuracy marker; they
        must not enter a daily series unless a caller requests legacy data.
        """
        params: dict[str, object] = {
            "property_id": property_id,
            "source": source,
            "scope": scope,
            "start": None if start is None else _day(start, name="start"),
            "end": None if end is None else _day(end, name="end"),
            "include_legacy": include_legacy,
        }
        rows = self.conn.execute(
            """
            SELECT property_id, source, "date", "scope", "key", metric, value, accuracy
            FROM metric_daily
            WHERE property_id = :property_id
              AND (:source IS NULL OR source = :source)
              AND (:scope  IS NULL OR "scope" = :scope)
              AND (:start  IS NULL OR "date" >= :start)
              AND (:end    IS NULL OR "date" <= :end)
              AND (:include_legacy OR accuracy IS NULL OR accuracy != 'legacy_unknown_granularity')
            ORDER BY "date", source, "scope", "key", metric
            """,
            params,
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- window aggregates --------------------------------------------------------------------

    def upsert_metric_window(
        self,
        property_id: str,
        source: str,
        start: date | str,
        end: date | str,
        *,
        scope: str = "total",
        key: str = "",
        metric: str,
        value: float,
        accuracy: str | None = None,
    ) -> None:
        """Insert or overwrite one window-aggregate metric value.

        Window aggregates (a weekly GSC query total, a Metrika visit count) carry
        their real ``[start, end]`` window in the key, so overlapping windows never
        overwrite each other and a window can never masquerade as a daily row.
        """
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO metric_windows (
                    property_id, source, start, "end", "scope", "key", metric, value, accuracy
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (property_id, source, start, "end", "scope", "key", metric)
                DO UPDATE SET
                    value    = excluded.value,
                    accuracy = excluded.accuracy
                """,
                (
                    property_id,
                    source,
                    _day(start, name="start"),
                    _day(end, name="end"),
                    scope,
                    key,
                    metric,
                    float(value),
                    accuracy,
                ),
            )

    def get_metric_windows(
        self,
        property_id: str,
        *,
        source: str | None = None,
        scope: str | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> list[JsonObject]:
        """Window aggregates for a property, optionally filtered by the window bounds."""
        params: dict[str, object] = {
            "property_id": property_id,
            "source": source,
            "scope": scope,
            "start": None if start is None else _day(start, name="start"),
            "end": None if end is None else _day(end, name="end"),
        }
        rows = self.conn.execute(
            """
            SELECT property_id, source, start, "end", "scope", "key", metric, value, accuracy
            FROM metric_windows
            WHERE property_id = :property_id
              AND (:source IS NULL OR source = :source)
              AND (:scope  IS NULL OR "scope" = :scope)
              AND (:start  IS NULL OR "end" >= :start)
              AND (:end    IS NULL OR start <= :end)
            ORDER BY start, "end", source, "scope", "key", metric
            """,
            params,
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    # -- context-aware GSC evidence (v6) -------------------------------------------------------

    def record_gsc_collection(
        self,
        *,
        dataset_id: str,
        identity: Mapping[str, Any],
        start: date,
        end: date,
        rows: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any],
    ) -> str:
        """Atomically persist a successful observation; exact replay is idempotent.

        Never merge rows between runs, even when the request window is identical.
        GSC's top-row and privacy limits preclude claiming complete coverage.
        """
        if dataset_id != content_hash(identity):
            raise ValueError("dataset fingerprint does not match identity")
        if start > end:
            raise ValueError("collection start must not exceed end")
        coverage = "truncated" if metadata.get("truncated") else "provider_limited"
        collection_id = content_hash(
            {
                "dataset_id": dataset_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "metadata": metadata,
                "rows": rows,
            }
        )
        with self.atomic():
            self.conn.execute(
                """
                INSERT INTO gsc_datasets (dataset_id, property_id, identity_json)
                VALUES (?, ?, ?) ON CONFLICT (dataset_id) DO NOTHING
                """,
                (dataset_id, identity["property_id"], canonical_json(identity)),
            )
            self.conn.execute(
                """
                INSERT INTO gsc_collections
                    (collection_id, dataset_id, start, "end", fetched_at, coverage,
                     metadata_json, rows_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (collection_id) DO NOTHING
                """,
                (
                    collection_id,
                    dataset_id,
                    start.isoformat(),
                    end.isoformat(),
                    str(metadata.get("fetched_at") or ""),
                    coverage,
                    canonical_json(metadata),
                    canonical_json(rows),
                ),
            )
        return collection_id

    def get_gsc_collection(self, collection_id: str) -> JsonObject | None:
        """Read exactly one observed response, including its request and coverage."""
        row = self.conn.execute(
            """
            SELECT c.*, d.identity_json
            FROM gsc_collections c JOIN gsc_datasets d USING (dataset_id)
            WHERE c.collection_id = ?
            """,
            (collection_id,),
        ).fetchone()
        if row is None:
            return None
        result = _row_to_dict(row)
        for name in ("identity", "metadata", "rows"):
            result[name] = _decode_json(result.pop(name + "_json"))
        return result

    def list_gsc_collections(
        self, dataset_id: str, *, limit: int = 100, offset: int = 0
    ) -> list[JsonObject]:
        """List bounded collection metadata, newest fetch first; never a merged series."""
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit must be 1..500 and offset nonnegative")
        rows = self.conn.execute(
            """
            SELECT collection_id, dataset_id, start, "end", fetched_at, coverage, metadata_json
            FROM gsc_collections WHERE dataset_id = ?
            ORDER BY fetched_at DESC, collection_id DESC LIMIT ? OFFSET ?
            """,
            (dataset_id, limit, offset),
        ).fetchall()
        results = [_row_to_dict(row) for row in rows]
        for item in results:
            item["metadata"] = _decode_json(item.pop("metadata_json"))
        return results

    # -- crawled pages ------------------------------------------------------------------------

    def upsert_page(
        self,
        property_id: str,
        url: str,
        *,
        status: int,
        index_state: str | None = None,
        canonical: str | None = None,
        title_hash: str | None = None,
        seen_at: datetime | str | None = None,
    ) -> None:
        """Record one crawl observation; the first observation keeps ``first_seen`` forever."""
        stamp = _timestamp(seen_at, name="seen_at")
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO pages (
                    property_id, url, status, index_state, canonical, title_hash,
                    first_seen, last_seen
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (property_id, url) DO UPDATE SET
                    status      = excluded.status,
                    index_state = excluded.index_state,
                    canonical   = excluded.canonical,
                    title_hash  = excluded.title_hash,
                    last_seen   = excluded.last_seen
                """,
                (
                    property_id,
                    url,
                    status,
                    index_state,
                    canonical,
                    title_hash,
                    stamp,
                    stamp,
                ),
            )

    def list_pages(self, property_id: str, *, limit: int = 1000) -> list[JsonObject]:
        """Crawled pages for a property, ordered by URL."""
        rows = self.conn.execute(
            """
            SELECT property_id, url, status, index_state, canonical, title_hash,
                   first_seen, last_seen
            FROM pages
            WHERE property_id = ?
            ORDER BY url
            LIMIT ?
            """,
            (property_id, max(0, int(limit))),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def record_gsc_sighting(
        self,
        property_id: str,
        url: str,
        *,
        seen_at: datetime | str | None = None,
    ) -> None:
        """Record that GSC search analytics mentioned ``url`` without touching crawl truth.

        A read-only analytics row must never overwrite crawl observations: an existing
        page keeps its ``status``/``index_state``/``canonical``/``title_hash`` and only
        ``last_seen`` advances. A never-crawled URL gains a ``gsc_search_analytics``
        placeholder row so the sighting is not lost.
        """
        stamp = _timestamp(seen_at, name="seen_at")
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO pages (
                    property_id, url, status, index_state, canonical, title_hash,
                    first_seen, last_seen
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (property_id, url) DO UPDATE SET
                    last_seen = excluded.last_seen
                """,
                (
                    property_id,
                    url,
                    0,
                    "gsc_search_analytics",
                    None,
                    None,
                    stamp,
                    stamp,
                ),
            )

    # -- issues -------------------------------------------------------------------------------

    def upsert_issue(
        self,
        rule_id: str,
        severity: str,
        property_id: str,
        url: str,
        detail: JsonObject | None = None,
        *,
        seen_at: datetime | str | None = None,
    ) -> str:
        """Record a rule violation and report what happened.

        Returns ``"new"`` on first sight, ``"reopened"`` when the issue was ``fixed`` and is
        still present, and ``"existing"`` otherwise. ``first_seen`` never moves; ``last_seen``,
        severity and ``detail`` follow the latest observation. A state such as ``ignored`` or
        ``accepted`` is preserved: only a confirmed fix is undone by a recurrence.
        """
        stamp = _timestamp(seen_at, name="seen_at")
        detail_json = None if detail is None else canonical_json(detail)
        with self._write_tx():
            existing = self.conn.execute(
                """
                SELECT first_seen, state
                FROM issues
                WHERE rule_id = ? AND property_id = ? AND url = ?
                """,
                (rule_id, property_id, url),
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO issues (
                        rule_id, severity, property_id, url, detail_json,
                        first_seen, last_seen, state
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
                    """,
                    (rule_id, severity, property_id, url, detail_json, stamp, stamp),
                )
                return "new"
            self.conn.execute(
                """
                UPDATE issues
                SET severity = ?,
                    detail_json = ?,
                    last_seen = ?,
                    state = CASE WHEN state = 'fixed' THEN 'open' ELSE state END
                WHERE rule_id = ? AND property_id = ? AND url = ?
                """,
                (severity, detail_json, stamp, rule_id, property_id, url),
            )
            reopened = existing["state"] == "fixed"
        return "reopened" if reopened else "existing"

    def list_issues(
        self,
        property_id: str,
        *,
        state: str | None = "open",
        severity: str | None = None,
        limit: int = 1000,
    ) -> list[JsonObject]:
        """Issues for a property, newest first. ``state=None`` returns every state."""
        params: dict[str, object] = {
            "property_id": property_id,
            "state": state,
            "severity": severity,
            "limit": max(0, int(limit)),
        }
        rows = self.conn.execute(
            """
            SELECT id, rule_id, severity, property_id, url, detail_json,
                   first_seen, last_seen, state
            FROM issues
            WHERE property_id = :property_id
              AND (:state    IS NULL OR state = :state)
              AND (:severity IS NULL OR severity = :severity)
            ORDER BY last_seen DESC, id
            LIMIT :limit
            """,
            params,
        ).fetchall()
        issues: list[JsonObject] = []
        for row in rows:
            item = _row_to_dict(row)
            raw_detail = cast(str | None, item.pop("detail_json"))
            item["detail"] = {} if raw_detail is None else _decode_json(raw_detail)
            issues.append(item)
        return issues

    def set_issue_state(self, issue_id: int, state: str) -> None:
        """Move an issue to ``state`` (``open``, ``fixed``, ``ignored``, ...).

        Raises :class:`KeyError` when the id does not exist: silently ignoring a typo would let
        a report claim that an issue was triaged when it was not.
        """
        with self._write_tx():
            cursor = self.conn.execute(
                "UPDATE issues SET state = ? WHERE id = ?", (state, issue_id)
            )
        if cursor.rowcount == 0:
            raise KeyError(f"issue {issue_id} not found")

    # -- indexing events ------------------------------------------------------------------------

    def upsert_indexing_event(
        self,
        provider: str,
        property_id: str,
        url: str,
        event: str,
        event_date: date | str,
        *,
        detail: JsonObject | None = None,
        seen_at: datetime | str | None = None,
    ) -> str:
        """Record one provider-reported indexing event; return ``"new"`` or ``"existing"``.

        ``(provider, property_id, url, event, event_date)`` is the identity, so replaying a
        provider sync never duplicates an event. ``first_seen`` is the first import and never
        moves; ``last_seen`` only advances. ``detail`` refreshes the stored payload when
        supplied, and a repeat without detail keeps the original evidence instead of erasing it.
        """
        identity = _indexing_event_identity(provider, property_id, url, event, event_date)
        stamp = _timestamp(seen_at, name="seen_at")
        detail_json = None if detail is None else canonical_json(detail)
        # BEGIN IMMEDIATE: the SELECT-then-write must not race a concurrent sync of the same
        # event (unique-key violation instead of idempotency). Nested callers join a batch.
        with self.atomic():
            existing = self.conn.execute(
                """
                SELECT 1
                FROM indexing_events
                WHERE provider = ? AND property_id = ? AND url = ? AND event = ?
                  AND event_date = ?
                """,
                identity,
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO indexing_events (
                        provider, property_id, url, event, event_date, detail_json,
                        first_seen, last_seen
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*identity, detail_json, stamp, stamp),
                )
                return "new"
            self.conn.execute(
                """
                UPDATE indexing_events
                SET last_seen = MAX(last_seen, ?),
                    detail_json = COALESCE(?, detail_json)
                WHERE provider = ? AND property_id = ? AND url = ? AND event = ?
                  AND event_date = ?
                """,
                (stamp, detail_json, *identity),
            )
        return "existing"

    def list_indexing_events(
        self,
        *,
        property_id: str | None = None,
        provider: str | None = None,
        url: str | None = None,
        event: str | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        limit: int = 1000,
    ) -> list[JsonObject]:
        """Indexing events newest first, optionally filtered and always bounded.

        ``start``/``end`` bound ``event_date`` inclusively. ``detail`` is decoded back into an
        object (``{}`` when the provider sent none), so callers never see the ``detail_json``
        column name.
        """
        params: dict[str, object] = {
            "property_id": property_id,
            "provider": provider,
            "url": url,
            "event": event,
            "start": None if start is None else _day(start, name="start"),
            "end": None if end is None else _day(end, name="end"),
            "limit": max(0, int(limit)),
        }
        rows = self.conn.execute(
            """
            SELECT provider, property_id, url, event, event_date, detail_json,
                   first_seen, last_seen
            FROM indexing_events
            WHERE (:property_id IS NULL OR property_id = :property_id)
              AND (:provider IS NULL OR provider = :provider)
              AND (:url      IS NULL OR url = :url)
              AND (:event    IS NULL OR event = :event)
              AND (:start    IS NULL OR event_date >= :start)
              AND (:end      IS NULL OR event_date <= :end)
            ORDER BY event_date DESC, url, event, provider
            LIMIT :limit
            """,
            params,
        ).fetchall()
        return [_indexing_event_row(row) for row in rows]

    def count_indexing_events(
        self,
        *,
        property_id: str | None = None,
        provider: str | None = None,
        url: str | None = None,
        event: str | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> int:
        """Number of indexing events matching the same filters as :meth:`list_indexing_events`.

        A bounded list cannot tell "exactly the cap" from "truncated"; the digest asks this
        once when it hits the cap so the limitation it prints is true.
        """
        params: dict[str, object] = {
            "property_id": property_id,
            "provider": provider,
            "url": url,
            "event": event,
            "start": None if start is None else _day(start, name="start"),
            "end": None if end is None else _day(end, name="end"),
        }
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM indexing_events
            WHERE (:property_id IS NULL OR property_id = :property_id)
              AND (:provider IS NULL OR provider = :provider)
              AND (:url      IS NULL OR url = :url)
              AND (:event    IS NULL OR event = :event)
              AND (:start    IS NULL OR event_date >= :start)
              AND (:end      IS NULL OR event_date <= :end)
            """,
            params,
        ).fetchone()
        return 0 if row is None else int(row["total"])

    # -- tasks (finding lifecycle) --------------------------------------------------------------

    def upsert_task(
        self,
        kind: str,
        property_id: str,
        url: str,
        rule_id: str,
        *,
        payload: JsonObject | None = None,
        state: str = "open",
        seen_at: datetime | str | None = None,
    ) -> str:
        """Record one observation of a finding as a task; return what happened.

        Returns ``"created"`` on first sight, ``"existing"`` when the task is already tracked,
        and ``"reopened"`` when a ``verified`` task was observed again -- the recurrence is a
        proven regression. ``dismissed`` tasks stay dismissed: only an explicit
        :meth:`update_task_state` brings them back.

        A repeated observation never resets triage: the original ``state`` and ``created_at``
        are preserved. Supplying ``payload`` refreshes the evidence and advances ``updated_at``;
        calling again without a payload is a true no-op.
        """
        identity = _task_identity(kind, property_id, url, rule_id)
        if state not in TASK_STATES:
            raise ValueError(
                f"unknown task state {state!r}; expected one of {', '.join(TASK_STATES)}"
            )
        stamp = _timestamp(seen_at, name="seen_at")
        payload_json = None if payload is None else canonical_json(payload)
        # BEGIN IMMEDIATE, not a deferred transaction: the SELECT-then-INSERT must not race a
        # concurrent crawl that observes the same finding (unique-key violation instead of
        # idempotency). Nested callers join their outer batch via ``atomic()``.
        with self.atomic():
            existing = self.conn.execute(
                """
                SELECT id, state
                FROM tasks
                WHERE kind = ? AND property_id = ? AND url = ? AND rule_id = ?
                """,
                identity,
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO tasks (
                        kind, property_id, url, rule_id, state, payload_json, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*identity, state, payload_json, stamp, stamp),
                )
                return "created"
            if payload_json is not None:
                self.conn.execute(
                    "UPDATE tasks SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (payload_json, stamp, existing["id"]),
                )
            reopened = existing["state"] == "verified"
            if reopened:
                self.conn.execute(
                    "UPDATE tasks SET state = 'open', updated_at = ? WHERE id = ?",
                    (stamp, existing["id"]),
                )
        return "reopened" if reopened else "existing"

    def list_tasks(
        self,
        *,
        property_id: str | None = None,
        kind: str | None = None,
        state: str | None = None,
        url: str | None = None,
        rule_id: str | None = None,
        limit: int = 1000,
    ) -> list[JsonObject]:
        """Tasks newest first, optionally filtered; ``state=None`` returns every state.

        An unknown ``state`` raises :class:`ValueError` instead of silently returning an empty
        list, so a typo in a filter cannot be mistaken for "no tasks".
        """
        if state is not None and state not in TASK_STATES:
            raise ValueError(
                f"unknown task state {state!r}; expected one of {', '.join(TASK_STATES)}"
            )
        params: dict[str, object] = {
            "property_id": property_id,
            "kind": kind,
            "state": state,
            "url": url,
            "rule_id": rule_id,
            "limit": max(0, int(limit)),
        }
        rows = self.conn.execute(
            """
            SELECT id, kind, property_id, url, rule_id, state, payload_json,
                   created_at, updated_at
            FROM tasks
            WHERE (:property_id IS NULL OR property_id = :property_id)
              AND (:kind   IS NULL OR kind = :kind)
              AND (:state  IS NULL OR state = :state)
              AND (:url    IS NULL OR url = :url)
              AND (:rule_id IS NULL OR rule_id = :rule_id)
            ORDER BY updated_at DESC, id DESC
            LIMIT :limit
            """,
            params,
        ).fetchall()
        return [_task_row(row) for row in rows]

    def count_tasks(
        self,
        *,
        property_id: str | None = None,
        kind: str | None = None,
        state: str | None = None,
        url: str | None = None,
        rule_id: str | None = None,
    ) -> int:
        """Number of tasks matching the same filters as :meth:`list_tasks`.

        The WHERE clause is kept in sync with :meth:`list_tasks` deliberately: two call sites
        are not worth a shared SQL builder, and an f-string query would weaken the audit trail.
        """
        if state is not None and state not in TASK_STATES:
            raise ValueError(
                f"unknown task state {state!r}; expected one of {', '.join(TASK_STATES)}"
            )
        params: dict[str, object] = {
            "property_id": property_id,
            "kind": kind,
            "state": state,
            "url": url,
            "rule_id": rule_id,
        }
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM tasks
            WHERE (:property_id IS NULL OR property_id = :property_id)
              AND (:kind   IS NULL OR kind = :kind)
              AND (:state  IS NULL OR state = :state)
              AND (:url    IS NULL OR url = :url)
              AND (:rule_id IS NULL OR rule_id = :rule_id)
            """,
            params,
        ).fetchone()
        return 0 if row is None else int(row["total"])

    def update_task_state(self, task_id: int, state: str) -> JsonObject:
        """Move one task to ``state`` and return the updated row.

        Only :data:`TASK_TRANSITIONS` moves are accepted; re-applying the current state is a
        no-op so a retried CLI call stays idempotent. An unknown id raises :class:`KeyError`
        and an invalid move raises :class:`ValueError`: silently ignoring either would let a
        report claim a fix that never happened.
        """
        if state not in TASK_STATES:
            raise ValueError(
                f"unknown task state {state!r}; expected one of {', '.join(TASK_STATES)}"
            )
        # Read and write in one IMMEDIATE transaction: two processes triaging the same task
        # must not both validate against a stale ``current`` and leave an impossible state.
        with self.atomic():
            row = self.conn.execute(
                """
                SELECT id, kind, property_id, url, rule_id, state, payload_json,
                       created_at, updated_at
                FROM tasks
                WHERE id = ?
                """,
                (task_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"task {task_id} not found")
            current = str(row["state"])
            if current == state:
                return _task_row(row)
            allowed = TASK_TRANSITIONS[current]
            if state not in allowed:
                raise ValueError(
                    f"invalid task transition {current} -> {state}; "
                    f"allowed from {current}: {', '.join(sorted(allowed))}"
                )
            self.conn.execute(
                "UPDATE tasks SET state = ?, updated_at = ? WHERE id = ?",
                (state, _now_iso(), task_id),
            )
            updated = self.conn.execute(
                """
                SELECT id, kind, property_id, url, rule_id, state, payload_json,
                       created_at, updated_at
                FROM tasks
                WHERE id = ?
                """,
                (task_id,),
            ).fetchone()
            if updated is None:  # pragma: no cover - the row cannot vanish inside the transaction
                raise KeyError(f"task {task_id} not found")
        return _task_row(updated)

    # -- snapshots ----------------------------------------------------------------------------

    def save_snapshot(self, kind: str, property_id: str, period: str, payload: JsonObject) -> str:
        """Store a gzipped report payload and return its canonical SHA-256.

        The hash covers the **uncompressed canonical JSON**, so identical payloads compare equal
        regardless of dict insertion order or gzip metadata. Re-saving the same period replaces
        the row, which keeps one snapshot per ``(kind, property_id, period)``.
        """
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object")
        canonical = canonical_json(payload).encode("utf-8")
        if len(canonical) > MAX_SNAPSHOT_BYTES:
            raise _snapshot_error("exceeds decoded byte budget")
        digest = hashlib.sha256(canonical).hexdigest()
        # mtime=0 removes a timestamp from the gzip header: the blob is reproducible too.
        blob = gzip.compress(canonical, mtime=0)
        if len(blob) > MAX_SNAPSHOT_BYTES + _SNAPSHOT_WIRE_OVERHEAD:
            raise _snapshot_error("exceeds compressed byte budget")
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO snapshots (
                    kind, property_id, period, content_hash, payload_gz, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (kind, property_id, period) DO UPDATE SET
                    content_hash = excluded.content_hash,
                    payload_gz   = excluded.payload_gz,
                    created_at   = excluded.created_at
                """,
                (kind, property_id, period, digest, blob, _now_iso()),
            )
        return digest

    def load_snapshot(self, kind: str, property_id: str, period: str) -> JsonObject | None:
        """Decode a stored snapshot, or return ``None`` when the period has none."""
        # Filter by storage type and length inside one SELECT, before SQLite
        # materializes an oversized BLOB in Python. Never repair rows on read.
        row = self.conn.execute(
            """
            SELECT CASE WHEN typeof(content_hash) = 'text' AND length(content_hash) = 64
                        THEN content_hash END AS content_hash,
                   CASE WHEN typeof(payload_gz) = 'blob' AND length(payload_gz) <= ?
                        THEN payload_gz END AS payload_gz
            FROM snapshots
            WHERE kind = ? AND property_id = ? AND period = ?
            """,
            (MAX_SNAPSHOT_BYTES + _SNAPSHOT_WIRE_OVERHEAD, kind, property_id, period),
        ).fetchone()
        if row is None:
            return None
        blob = row["payload_gz"]
        digest = row["content_hash"]
        if not isinstance(blob, bytes) or not isinstance(digest, str):
            raise _snapshot_error("has invalid metadata or exceeds compressed byte budget")
        try:
            # Writer emits one gzip member. Check CRC/EOF and reject trailing
            # bytes; never expand more than limit+1 even for hostile BLOBs.
            decoder = zlib.decompressobj(31)
            raw = decoder.decompress(blob, MAX_SNAPSHOT_BYTES + 1)
            if len(raw) > MAX_SNAPSHOT_BYTES:
                raise _snapshot_error("exceeds decoded byte budget")
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise _snapshot_error("has an incomplete or invalid gzip stream")
            if hashlib.sha256(raw).hexdigest() != digest:
                raise _snapshot_error("failed content hash verification")
            decoded = json.loads(raw)
            if not isinstance(decoded, dict) or canonical_json(decoded).encode("utf-8") != raw:
                raise _snapshot_error("is not a canonical JSON object")
        except (zlib.error, ValueError, UnicodeError, RecursionError) as exc:
            raise _snapshot_error("has an invalid gzip or JSON payload") from exc
        return cast(JsonObject, decoded)

    def list_snapshot_periods(self, kind: str, property_id: str, *, limit: int = 20) -> list[str]:
        """Stored snapshot periods for ``kind``/``property_id``, newest period first."""
        rows = self.conn.execute(
            """
            SELECT period
            FROM snapshots
            WHERE kind = ? AND property_id = ?
            ORDER BY period DESC
            LIMIT ?
            """,
            (kind, property_id, max(0, int(limit))),
        ).fetchall()
        return [str(row["period"]) for row in rows]

    # -- delivery de-duplication --------------------------------------------------------------

    def record_send(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        channel: str,
        *,
        status: str = "sent",
        sent_at: datetime | str | None = None,
    ) -> bool:
        """Claim a delivery slot. Returns ``False`` when this exact send already happened.

        The primary key includes ``content_hash``: unchanged content is never re-sent, while a
        changed report legitimately opens a new slot. A duplicate never overwrites the original
        row (its timestamp and status stay the audit trail of the first attempt).
        """
        with self._write_tx():
            cursor = self.conn.execute(
                """
                INSERT INTO sends (
                    kind, property_id, period, content_hash, channel, sent_at, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (kind, property_id, period, channel, content_hash) DO NOTHING
                """,
                (
                    kind,
                    property_id,
                    period,
                    content_hash,
                    channel,
                    _timestamp(sent_at, name="sent_at"),
                    status,
                ),
            )
        return cursor.rowcount == 1

    def claim_report_delivery(
        self,
        kind: str,
        property_id: str,
        period: str,
        digest: str,
        channel: str,
        *,
        only_on_change: bool = True,
    ) -> tuple[str, int | None]:
        """Commit an attempt before any transport call; never expire uncertain sends."""
        if self.path == ":memory:" or self._batch_depth:
            raise ValueError("report delivery requires an independently committed file ledger")
        if channel not in {"email", "telegram"} or not all((kind, property_id, period, digest)):
            raise ValueError("invalid report delivery identity")
        with self.atomic():
            held = self.conn.execute(
                """
                SELECT id FROM report_delivery_attempts
                WHERE kind = ? AND property_id = ? AND channel = ?
                  AND status IN ('pending', 'unknown_outcome')
                """,
                (kind, property_id, channel),
            ).fetchone()
            if held is not None:
                return "unknown_outcome", int(held["id"])
            # Honor historical successful delivery rows without inventing old attempts.
            if only_on_change and self.was_sent(kind, property_id, period, digest, channel):
                return "sent", None
            cursor = self.conn.execute(
                """
                INSERT INTO report_delivery_attempts
                    (kind, property_id, period, content_hash, channel, status, claimed_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    kind,
                    property_id,
                    period,
                    digest,
                    channel,
                    utc_now().isoformat(timespec="microseconds"),
                ),
            )
            if cursor.lastrowid is None:
                raise RuntimeError("delivery attempt was not inserted")
            return "claimed", int(cursor.lastrowid)

    def finish_report_delivery(self, attempt_id: int, *, accepted: bool) -> bool:
        """Fence late workers; publish legacy successful-send evidence in the same transaction."""
        if self._batch_depth:
            raise ValueError("delivery completion requires its own transaction")
        with self.atomic():
            attempt = self.conn.execute(
                "SELECT * FROM report_delivery_attempts WHERE id = ? AND status = 'pending'",
                (attempt_id,),
            ).fetchone()
            if attempt is None:
                return False
            stamp = utc_now().isoformat(timespec="microseconds")
            updated = self.conn.execute(
                """
                UPDATE report_delivery_attempts SET status = ?, finished_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                ("sent" if accepted else "unknown_outcome", stamp, attempt_id),
            )
            if updated.rowcount != 1:
                return False
            if accepted:
                self.record_send(
                    attempt["kind"],
                    attempt["property_id"],
                    attempt["period"],
                    attempt["content_hash"],
                    attempt["channel"],
                    sent_at=stamp,
                )
            return True

    def list_report_deliveries(
        self, *, unresolved_only: bool = True, limit: int = 100, offset: int = 0
    ) -> list[JsonObject]:
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit must be 1..500 and offset nonnegative")
        rows = self.conn.execute(
            """
            SELECT * FROM report_delivery_attempts
            WHERE (? = 0 OR status IN ('pending','unknown_outcome'))
            ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (int(unresolved_only), limit, offset),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def count_report_deliveries(self, *, unresolved_only: bool = True) -> int:
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM report_delivery_attempts "
                "WHERE (? = 0 OR status IN ('pending','unknown_outcome'))",
                (int(unresolved_only),),
            ).fetchone()[0]
        )

    def reconcile_report_delivery(
        self,
        attempt_id: int,
        *,
        expected_claimed_at: str,
        expected_status: str,
        resolution: str,
        evidence_ref: str,
        workers_stopped: bool = False,
    ) -> None:
        """Operator attestation of the entire channel outcome; never contact a transport."""
        if not workers_stopped or self._batch_depth:
            raise ValueError("stop delivery workers and reconcile in a committed transaction")
        if expected_status not in {"pending", "unknown_outcome"}:
            raise ValueError("only an unresolved delivery can be reconciled")
        if resolution not in {"confirmed_sent", "confirmed_not_sent"}:
            raise ValueError("invalid delivery resolution")
        if not evidence_ref.strip() or len(evidence_ref) > 512:
            raise ValueError("provide a nonsecret evidence reference of 1..512 characters")
        with self.atomic():
            attempt = self.conn.execute(
                "SELECT * FROM report_delivery_attempts WHERE id = ?",
                (attempt_id,),
            ).fetchone()
            if (
                attempt is None
                or attempt["claimed_at"] != expected_claimed_at
                or attempt["status"] != expected_status
            ):
                raise ValueError("delivery attempt changed; inspect ledger again")
            stamp = utc_now().isoformat(timespec="microseconds")
            accepted = resolution == "confirmed_sent"
            cursor = self.conn.execute(
                """
                UPDATE report_delivery_attempts
                SET status = ?, reconciled_from = ?, reconciled_at = ?, evidence_ref = ?
                WHERE id = ? AND claimed_at = ? AND status = ?
                """,
                (
                    "sent" if accepted else "failed_safe",
                    expected_status,
                    stamp,
                    evidence_ref.strip(),
                    attempt_id,
                    expected_claimed_at,
                    expected_status,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("delivery attempt changed")
            if accepted:
                self.record_send(
                    attempt["kind"],
                    attempt["property_id"],
                    attempt["period"],
                    attempt["content_hash"],
                    attempt["channel"],
                    sent_at=stamp,
                )

    def claim_provider_write(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        *,
        quota: LocalQuotaReservation | None = None,
        attempt_urls: Sequence[str] | None = None,
    ) -> str:
        """Reserve one write key atomically, independent of payload hash.

        Historical collisions are retained and block reuse. Pending rows are never
        automatically expired: a crashed worker may already have sent the request.
        """
        if period.startswith("indexing-recovery:"):
            return "conflict"
        if self.path == ":memory:":
            raise ValueError("provider write requires a file-backed ledger")
        if self._batch_depth:
            raise ValueError("provider write claim requires its own committed transaction")
        if attempt_urls is not None and (
            kind not in {"recrawl", "bing_submit", "indexnow"}
            or not attempt_urls
            or isinstance(attempt_urls, str)
            or any(not isinstance(url, str) or not url for url in attempt_urls)
            or len(set(attempt_urls)) != len(attempt_urls)
        ):
            raise ValueError("indexing journal requires nonempty unique ordered URLs")
        with self.atomic():
            rows = self.conn.execute(
                """
                SELECT content_hash, status FROM sends
                WHERE kind = ? AND property_id = ? AND period = ? AND channel = 'write'
                """,
                (kind, property_id, period),
            ).fetchall()
            if rows:
                if any(row["content_hash"] != content_hash for row in rows):
                    return "conflict"
                if rows[0]["status"] == "sent":
                    return "sent"
                if rows[0]["status"] == "recovery_transferred":
                    return "conflict"
                if rows[0]["status"] != "failed_safe":
                    return "unknown_outcome"
            # A different key (including force or a new scheduler day) must not
            # bypass an unresolved operation on the same action and target.
            unresolved = self.conn.execute(
                """
                SELECT 1 FROM sends
                WHERE kind = ? AND property_id = ? AND channel = 'write'
                  AND status NOT IN ('sent', 'failed_safe', 'recovery_transferred')
                LIMIT 1
                """,
                (kind, property_id),
            ).fetchone()
            if unresolved is not None:
                return "unknown_outcome"
            if quota is not None:
                if kind != "indexnow" or quota.provider != "indexnow":
                    raise ValueError("only IndexNow write claims support local quota reservation")
                if not self._reserve_local_quota(property_id, quota):
                    return "quota_exceeded"
            now = utc_now().isoformat(timespec="microseconds")
            if rows:
                # Only a human-confirmed no-effect attempt can be retried. Keep the
                # original digest binding and a separate reconciliation audit record.
                self.conn.execute(
                    """
                    UPDATE sends SET status = 'pending', sent_at = ?
                    WHERE kind = ? AND property_id = ? AND period = ?
                      AND channel = 'write' AND content_hash = ? AND status = 'failed_safe'
                    """,
                    (now, kind, property_id, period, content_hash),
                )
            else:
                inserted = self.record_send(
                    kind, property_id, period, content_hash, "write", status="pending", sent_at=now
                )
                if not inserted:
                    raise RuntimeError("provider write claim was not inserted")
            if attempt_urls is not None:
                cursor = self.conn.execute(
                    """
                    INSERT INTO indexing_attempts
                        (kind, property_id, period, content_hash, claimed_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (kind, property_id, period, content_hash, now),
                )
                self.conn.executemany(
                    """
                    INSERT INTO indexing_attempt_items (attempt_id, ordinal, url, status)
                    VALUES (?, ?, ?, 'planned')
                    """,
                    [(cursor.lastrowid, i, url) for i, url in enumerate(attempt_urls)],
                )
            return "claimed"

    def active_indexing_attempt(
        self, kind: str, property_id: str, period: str, content_hash: str
    ) -> int:
        """Resolve the journal belonging to the currently pending exact claim."""
        row = self.conn.execute(
            """
            SELECT a.id FROM indexing_attempts a JOIN sends s
              ON s.kind = a.kind AND s.property_id = a.property_id AND s.period = a.period
              AND s.content_hash = a.content_hash AND s.sent_at = a.claimed_at
            WHERE a.kind = ? AND a.property_id = ? AND a.period = ? AND a.content_hash = ?
              AND s.channel = 'write' AND s.status = 'pending'
            """,
            (kind, property_id, period, content_hash),
        ).fetchone()
        if row is None:
            raise ValueError("pending indexing attempt not found")
        return int(row["id"])

    def _require_active_indexing_attempt(self, attempt_id: int) -> None:
        row = self.conn.execute(
            """
            SELECT 1 FROM indexing_attempts a JOIN sends s
              ON s.kind = a.kind AND s.property_id = a.property_id AND s.period = a.period
              AND s.content_hash = a.content_hash AND s.sent_at = a.claimed_at
            WHERE a.id = ? AND s.channel = 'write' AND s.status = 'pending'
            """,
            (attempt_id,),
        ).fetchone()
        if row is None:
            raise ValueError("indexing attempt no longer owns the pending claim")

    def begin_indexing_dispatch(self, attempt_id: int, ordinal: int, url: str) -> None:
        """Commit dispatch intent before the external call; never replay an intent."""
        if self._batch_depth:
            raise ValueError("dispatch requires an independently committed transaction")
        with self.atomic():
            self._require_active_indexing_attempt(attempt_id)
            cursor = self.conn.execute(
                """
                UPDATE indexing_attempt_items SET status = 'dispatching', started_at = ?
                WHERE attempt_id = ? AND ordinal = ? AND url = ? AND status = 'planned'
                """,
                (utc_now().isoformat(timespec="microseconds"), attempt_id, ordinal, url),
            )
            if cursor.rowcount != 1:
                raise ValueError("indexing item is not eligible for dispatch")

    def finish_indexing_dispatch(
        self,
        attempt_id: int,
        ordinal: int,
        url: str,
        status: str,
        *,
        error_code: str | None = None,
        task_id: str | None = None,
        quota_remainder: int | None = None,
    ) -> None:
        """Record a known provider response or ambiguity, never infer nonexecution.

        The caller can atomically update the indexing state projection with this result.
        """
        if status not in {"accepted", "already_queued", "unknown_outcome"}:
            raise ValueError("invalid dispatch result")
        if (status == "unknown_outcome") != bool(error_code):
            raise ValueError("ambiguous outcomes require an error code")
        if status == "accepted" and not task_id:
            raise ValueError("accepted recrawl requires a task receipt")
        if status == "unknown_outcome" and (task_id is not None or quota_remainder is not None):
            raise ValueError("ambiguous outcome cannot claim a receipt")
        with self.atomic():
            self._require_active_indexing_attempt(attempt_id)
            cursor = self.conn.execute(
                """
                UPDATE indexing_attempt_items
                SET status = ?, finished_at = ?, error_code = ?, task_id = ?, quota_remainder = ?
                WHERE attempt_id = ? AND ordinal = ? AND url = ? AND status = 'dispatching'
                """,
                (
                    status,
                    utc_now().isoformat(timespec="microseconds"),
                    error_code,
                    task_id,
                    quota_remainder,
                    attempt_id,
                    ordinal,
                    url,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("indexing dispatch result does not match an active intent")

    def begin_indexing_batch_dispatch(
        self, attempt_id: int, start: int, urls: Sequence[str]
    ) -> None:
        """Commit the complete contiguous chunk before calling a batch adapter."""
        if self._batch_depth:
            raise ValueError("dispatch requires an independently committed transaction")
        if not urls:
            raise ValueError("empty dispatch chunk")
        with self.atomic():
            self._require_active_indexing_attempt(attempt_id)
            attempt = self.get_indexing_attempt(attempt_id)
            if attempt is None or attempt["kind"] not in {"bing_submit", "indexnow"}:
                raise ValueError("batch dispatch requires a batch provider attempt")
            previous = self.conn.execute(
                """
                SELECT 1 FROM indexing_attempt_items
                WHERE attempt_id = ? AND status IN ('dispatching','unknown_outcome')
                LIMIT 1
                """,
                (attempt_id,),
            ).fetchone()
            if previous is not None:
                raise ValueError("previous batch dispatch is unresolved")
            stamp = utc_now().isoformat(timespec="microseconds")
            for ordinal, url in enumerate(urls, start):
                cursor = self.conn.execute(
                    """
                    UPDATE indexing_attempt_items SET status = 'dispatching', started_at = ?
                    WHERE attempt_id = ? AND ordinal = ? AND url = ? AND status = 'planned'
                    """,
                    (stamp, attempt_id, ordinal, url),
                )
                if cursor.rowcount != 1:
                    raise ValueError("indexing item is not eligible for dispatch")

    def finish_indexing_batch_dispatch(
        self,
        attempt_id: int,
        start: int,
        urls: Sequence[str],
        *,
        accepted: bool,
        error_code: str | None = None,
    ) -> None:
        """Record aggregate acceptance or uncertainty, never individual indexing success."""
        if not urls or accepted == bool(error_code):
            raise ValueError("invalid batch outcome")
        with self.atomic():
            self._require_active_indexing_attempt(attempt_id)
            attempt = self.get_indexing_attempt(attempt_id)
            if attempt is None or attempt["kind"] not in {"bing_submit", "indexnow"}:
                raise ValueError("batch receipt requires a batch provider attempt")
            active = self.conn.execute(
                """
                SELECT ordinal, url FROM indexing_attempt_items
                WHERE attempt_id = ? AND status = 'dispatching' ORDER BY ordinal
                """,
                (attempt_id,),
            ).fetchall()
            if [(row["ordinal"], row["url"]) for row in active] != list(enumerate(urls, start)):
                raise ValueError("batch receipt must match the entire active chunk")
            stamp = utc_now().isoformat(timespec="microseconds")
            for ordinal, url in enumerate(urls, start):
                cursor = self.conn.execute(
                    """
                    UPDATE indexing_attempt_items
                    SET status = ?, finished_at = ?, error_code = ?
                    WHERE attempt_id = ? AND ordinal = ? AND url = ? AND status = 'dispatching'
                    """,
                    (
                        "accepted" if accepted else "unknown_outcome",
                        stamp,
                        error_code,
                        attempt_id,
                        ordinal,
                        url,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ValueError("batch receipt does not match an active intent")

    def get_indexing_attempt(self, attempt_id: int) -> JsonObject | None:
        row = self.conn.execute(
            "SELECT * FROM indexing_attempts WHERE id = ?", (attempt_id,)
        ).fetchone()
        return None if row is None else _row_to_dict(row)

    def indexing_attempt_counts(self, attempt_id: int) -> dict[str, int]:
        """Count dispatch states without paging or inferring missing outcomes."""
        rows = self.conn.execute(
            """
            SELECT status, COUNT(*) AS total FROM indexing_attempt_items
            WHERE attempt_id = ? GROUP BY status
            """,
            (attempt_id,),
        ).fetchall()
        return {str(row["status"]): int(row["total"]) for row in rows}

    def count_indexing_attempts(self, attempt_id: int | None = None) -> int:
        if attempt_id is None:
            row = self.conn.execute("SELECT COUNT(*) FROM indexing_attempts").fetchone()
        else:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM indexing_attempt_items WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
        return int(row[0])

    def list_indexing_attempts(self, *, limit: int = 100, offset: int = 0) -> list[JsonObject]:
        """Bounded history of claim attempts, including historical reconciled attempts."""
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit must be 1..500 and offset nonnegative")
        rows = self.conn.execute(
            "SELECT * FROM indexing_attempts ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def list_indexing_attempt_items(
        self, attempt_id: int, *, limit: int = 100, offset: int = 0
    ) -> list[JsonObject]:
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit must be 1..500 and offset nonnegative")
        rows = self.conn.execute(
            """
            SELECT i.*, r.resolution AS operator_resolution,
                   r.evidence_ref AS operator_evidence_ref,
                   r.reconciled_at AS operator_reconciled_at
            FROM indexing_attempt_items i LEFT JOIN indexing_item_reconciliations r
              ON r.attempt_id = i.attempt_id AND r.ordinal = i.ordinal
            WHERE i.attempt_id = ? ORDER BY i.ordinal LIMIT ? OFFSET ?
            """,
            (attempt_id, limit, offset),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def reconcile_indexing_item(
        self,
        attempt_id: int,
        ordinal: int,
        url: str,
        *,
        expected_claimed_at: str,
        expected_status: str,
        expected_started_at: str | None,
        expected_finished_at: str | None,
        resolution: str,
        evidence_ref: str,
        workers_stopped: bool = False,
    ) -> int:
        """Append operator evidence without rewriting dispatch history or releasing the hold."""
        if not workers_stopped:
            raise ValueError("stop all write workers before reconciliation")
        if self._batch_depth:
            raise ValueError("reconciliation requires its own committed transaction")
        if expected_status not in {"planned", "dispatching", "unknown_outcome"}:
            raise ValueError("only unresolved items can be reconciled")
        if resolution not in {"confirmed_applied", "confirmed_not_applied"}:
            raise ValueError("invalid reconciliation resolution")
        if expected_status == "planned" and resolution != "confirmed_not_applied":
            raise ValueError("no dispatch intent cannot attest an applied attempt")
        if not evidence_ref.strip() or len(evidence_ref) > 512:
            raise ValueError("provide a nonsecret evidence reference of 1..512 characters")
        with self.atomic():
            if self.get_indexing_settlement(attempt_id) is not None:
                raise ValueError("attempt already settled")
            row = self.conn.execute(
                """
                SELECT a.kind, a.property_id, a.period, a.content_hash, a.claimed_at,
                       i.status, i.started_at, i.finished_at
                FROM indexing_attempts a JOIN indexing_attempt_items i ON i.attempt_id = a.id
                JOIN sends s ON s.kind = a.kind AND s.property_id = a.property_id
                  AND s.period = a.period AND s.content_hash = a.content_hash
                  AND s.sent_at = a.claimed_at AND s.channel = 'write'
                WHERE a.id = ? AND i.ordinal = ? AND i.url = ?
                  AND s.status IN ('pending','unknown_outcome')
                """,
                (attempt_id, ordinal, url),
            ).fetchone()
            if row is None or (
                row["claimed_at"],
                row["status"],
                row["started_at"],
                row["finished_at"],
            ) != (expected_claimed_at, expected_status, expected_started_at, expected_finished_at):
                raise ValueError("attempt or item changed; inspect write-attempts again")
            if (
                self.conn.execute(
                    "SELECT 1 FROM indexing_item_reconciliations "
                    "WHERE attempt_id = ? AND ordinal = ?",
                    (attempt_id, ordinal),
                ).fetchone()
                is not None
            ):
                raise ValueError("item already has a reconciliation attestation")
            # Fence late dispatch/receipt updates. This does not stop an already running
            # external request, hence the mandatory stopped-workers attestation.
            self.conn.execute(
                """
                UPDATE sends SET status = 'unknown_outcome'
                WHERE kind = ? AND property_id = ? AND period = ? AND content_hash = ?
                  AND sent_at = ? AND channel = 'write' AND status = 'pending'
                """,
                (
                    row["kind"],
                    row["property_id"],
                    row["period"],
                    row["content_hash"],
                    expected_claimed_at,
                ),
            )
            cursor = self.conn.execute(
                """
                INSERT INTO indexing_item_reconciliations
                    (attempt_id, ordinal, url, previous_status, resolution, evidence_ref,
                     reconciled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    ordinal,
                    url,
                    expected_status,
                    resolution,
                    evidence_ref.strip(),
                    utc_now().isoformat(timespec="microseconds"),
                ),
            )
            return int(cursor.lastrowid or 0)

    def indexing_recovery_summary(self, attempt_id: int) -> JsonObject:
        """Count evidence categories; candidates are not permission to dispatch."""
        if self.get_indexing_attempt(attempt_id) is None:
            raise ValueError("indexing attempt not found")
        rows = self.conn.execute(
            """
            SELECT CASE
                WHEN i.status IN ('accepted','already_queued')
                    OR r.resolution = 'confirmed_applied' THEN 'do_not_replay'
                WHEN r.resolution = 'confirmed_not_applied' THEN 'attested_no_effect'
                WHEN i.status = 'planned' THEN 'no_dispatch_intent'
                ELSE 'unresolved'
            END AS category, COUNT(*) AS total
            FROM indexing_attempt_items i LEFT JOIN indexing_item_reconciliations r
              ON r.attempt_id = i.attempt_id AND r.ordinal = i.ordinal
            WHERE i.attempt_id = ? GROUP BY category
            """,
            (attempt_id,),
        ).fetchall()
        return {
            "counts": {str(row["category"]): int(row["total"]) for row in rows},
            "dispatch_authorized": False,
        }

    def preview_indexing_settlement(self, attempt_id: int) -> JsonObject:
        """Build a deterministic recovery manifest; no claim or provider mutation."""
        parent = self.conn.execute(
            """
            SELECT a.*, s.status AS claim_status
            FROM indexing_attempts a JOIN sends s
              ON s.kind = a.kind AND s.property_id = a.property_id AND s.period = a.period
              AND s.content_hash = a.content_hash AND s.sent_at = a.claimed_at
              AND s.channel = 'write'
            WHERE a.id = ? AND s.status IN ('pending','unknown_outcome')
            """,
            (attempt_id,),
        ).fetchone()
        if parent is None:
            raise ValueError("attempt does not own an unresolved claim")
        existing = self.conn.execute(
            "SELECT 1 FROM indexing_recovery_settlements WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        if existing is not None:
            raise ValueError("attempt already settled")
        rows = self.conn.execute(
            """
            SELECT i.*, r.id AS audit_id, r.resolution AS operator_resolution,
                   r.evidence_ref, r.reconciled_at
            FROM indexing_attempt_items i LEFT JOIN indexing_item_reconciliations r
              ON r.attempt_id = i.attempt_id AND r.ordinal = i.ordinal
            WHERE i.attempt_id = ? ORDER BY i.ordinal
            """,
            (attempt_id,),
        ).fetchall()
        if not rows:
            raise ValueError("attempt has no membership evidence")
        confirmed: list[str] = []
        candidates: list[str] = []
        unresolved: list[str] = []
        for row in rows:
            url = str(row["url"])
            if row["status"] in {"accepted", "already_queued"} or (
                row["operator_resolution"] == "confirmed_applied"
            ):
                confirmed.append(url)
            elif row["operator_resolution"] == "confirmed_not_applied" or (
                row["status"] == "planned"
                and row["started_at"] is None
                and row["finished_at"] is None
            ):
                candidates.append(url)
            else:
                unresolved.append(url)
        snapshot = {"parent": _row_to_dict(parent), "items": [_row_to_dict(row) for row in rows]}
        digest = hashlib.sha256(canonical_json(snapshot).encode("utf-8")).hexdigest()
        return {
            "attempt_id": attempt_id,
            "snapshot_hash": digest,
            "claim_status": parent["claim_status"],
            "confirmed_urls": confirmed,
            "candidate_urls": candidates,
            "unresolved_urls": unresolved,
            "settlement_eligible": not unresolved,
            "dispatch_authorized": False,
        }

    def settle_indexing_attempt(
        self,
        attempt_id: int,
        *,
        expected_snapshot_hash: str,
        evidence_ref: str,
        workers_stopped: bool = False,
    ) -> JsonObject:
        """Seal exact recovery evidence; mixed batches remain held until atomic handoff."""
        if not workers_stopped:
            raise ValueError("stop all write workers before settlement")
        if self._batch_depth:
            raise ValueError("settlement requires its own committed transaction")
        if not evidence_ref.strip() or len(evidence_ref) > 512:
            raise ValueError("provide a nonsecret evidence reference of 1..512 characters")
        with self.atomic():
            manifest = self.preview_indexing_settlement(attempt_id)
            if manifest["snapshot_hash"] != expected_snapshot_hash:
                raise ValueError("settlement snapshot changed; preview again")
            if manifest["unresolved_urls"]:
                raise ValueError("unresolved dispatches prevent settlement")
            parent = self.get_indexing_attempt(attempt_id)
            if parent is None:
                raise ValueError("attempt not found")
            if not manifest["candidate_urls"]:
                outcome, new_status = "all_applied", "sent"
            elif not manifest["confirmed_urls"]:
                outcome = "all_no_effect"
                # A recovery successor still owns the remainder of its lineage.
                # Releasing it here would allow ordinary scheduling to replay the
                # predecessor's already accepted URLs before an explicit retry.
                new_status = (
                    "unknown_outcome"
                    if self.get_indexing_recovery_predecessor(attempt_id) is not None
                    else "failed_safe"
                )
            else:
                outcome, new_status = "mixed_held", "unknown_outcome"
            stamp = utc_now().isoformat(timespec="microseconds")
            cursor = self.conn.execute(
                """
                UPDATE sends SET status = ?, sent_at = ?
                WHERE kind = ? AND property_id = ? AND period = ? AND content_hash = ?
                  AND channel = 'write' AND status = ? AND sent_at = ?
                """,
                (
                    new_status,
                    parent["claimed_at"] if new_status == "unknown_outcome" else stamp,
                    parent["kind"],
                    parent["property_id"],
                    parent["period"],
                    parent["content_hash"],
                    manifest["claim_status"],
                    parent["claimed_at"],
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("claim changed during settlement")
            manifest["outcome"] = outcome
            manifest["hold_retained"] = new_status == "unknown_outcome"
            self.conn.execute(
                """
                INSERT INTO indexing_recovery_settlements
                    (attempt_id, snapshot_hash, manifest_json, outcome, evidence_ref, settled_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    expected_snapshot_hash,
                    canonical_json(manifest),
                    outcome,
                    evidence_ref.strip(),
                    stamp,
                ),
            )
            return manifest

    def get_indexing_settlement(self, attempt_id: int) -> JsonObject | None:
        row = self.conn.execute(
            "SELECT * FROM indexing_recovery_settlements WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        return None if row is None else _row_to_dict(row)

    def claim_indexing_recovery(
        self,
        source_attempt_id: int,
        snapshot_hash: str,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        urls: Sequence[str],
        *,
        quota: LocalQuotaReservation | None = None,
    ) -> str:
        """Atomically transfer a sealed mixed hold into a fresh exact-candidate claim.

        This is an admission primitive, not a provider dispatch or evidence verifier.
        A linked claim cannot be independently rearmed through the ordinary write gate.
        """
        if self.path == ":memory:" or self._batch_depth:
            raise ValueError("recovery requires an independently committed file ledger")
        if type(source_attempt_id) is not int or source_attempt_id <= 0:
            raise ValueError("invalid recovery attempt id")
        if period != f"indexing-recovery:{source_attempt_id}":
            raise ValueError("invalid recovery key")
        if (
            not urls
            or isinstance(urls, str)
            or any(not isinstance(url, str) or not url for url in urls)
            or len(set(urls)) != len(urls)
        ):
            raise ValueError("recovery requires nonempty unique ordered URLs")
        if kind == "indexnow":
            if (
                quota is None
                or quota.provider != "indexnow"
                or quota.kind != "submit"
                or quota.units != len(urls)
            ):
                raise ValueError("IndexNow recovery requires exact candidate quota reservation")
        elif kind not in {"recrawl", "bing_submit"} or quota is not None:
            raise ValueError("invalid recovery action or quota")
        with self.atomic():
            source = self.get_indexing_attempt(source_attempt_id)
            sealed = self.get_indexing_settlement(source_attempt_id)
            if (
                source is None
                or sealed is None
                or not (
                    sealed["outcome"] == "mixed_held"
                    or (
                        sealed["outcome"] == "all_no_effect"
                        and self.get_indexing_recovery_predecessor(source_attempt_id) is not None
                    )
                )
            ):
                raise ValueError("recovery requires a sealed mixed or linked no-effect attempt")
            if source["kind"] != kind or source["property_id"] != property_id:
                raise ValueError("recovery action or target differs from source")
            manifest = json.loads(sealed["manifest_json"])
            if (
                sealed["snapshot_hash"] != snapshot_hash
                or manifest["snapshot_hash"] != snapshot_hash
            ):
                raise ValueError("recovery snapshot differs from sealed manifest")
            if manifest["candidate_urls"] != list(urls) or manifest["unresolved_urls"]:
                raise ValueError("recovery membership must exactly match sealed candidates")
            if set(urls).intersection(manifest["confirmed_urls"]):
                raise ValueError("recovery includes confirmed URLs")
            link = self.conn.execute(
                "SELECT * FROM indexing_recovery_handoffs WHERE source_attempt_id = ?",
                (source_attempt_id,),
            ).fetchone()
            if link is not None:
                if link["successor_hash"] != content_hash or link["successor_period"] != period:
                    return "conflict"
                successor = self.conn.execute(
                    """
                    SELECT status FROM sends WHERE kind = ? AND property_id = ?
                    AND period = ? AND content_hash = ? AND channel = 'write'
                    """,
                    (kind, property_id, period, content_hash),
                ).fetchone()
                return (
                    "sent"
                    if successor is not None and successor["status"] == "sent"
                    else "unknown_outcome"
                )
            holds = self.conn.execute(
                """
                SELECT period, content_hash, sent_at, status FROM sends
                WHERE kind = ? AND property_id = ? AND channel = 'write'
                  AND status NOT IN ('sent','failed_safe','recovery_transferred')
                """,
                (kind, property_id),
            ).fetchall()
            if len(holds) != 1 or tuple(holds[0]) != (
                source["period"],
                source["content_hash"],
                source["claimed_at"],
                "unknown_outcome",
            ):
                return "unknown_outcome"
            if (
                self.conn.execute(
                    "SELECT 1 FROM sends WHERE kind = ? AND property_id = ? "
                    "AND period = ? AND channel = 'write'",
                    (kind, property_id, period),
                ).fetchone()
                is not None
            ):
                return "conflict"
            if quota is not None and not self._reserve_local_quota(property_id, quota):
                return "quota_exceeded"
            now = utc_now().isoformat(timespec="microseconds")
            if not self.record_send(
                kind, property_id, period, content_hash, "write", status="pending", sent_at=now
            ):
                raise RuntimeError("successor claim was not inserted")
            cursor = self.conn.execute(
                """
                INSERT INTO indexing_attempts (kind, property_id, period, content_hash, claimed_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (kind, property_id, period, content_hash, now),
            )
            if cursor.lastrowid is None:
                raise RuntimeError("successor attempt was not inserted")
            child_id = int(cursor.lastrowid)
            self.conn.executemany(
                """
                INSERT INTO indexing_attempt_items (attempt_id, ordinal, url, status)
                VALUES (?, ?, ?, 'planned')
                """,
                [(child_id, i, url) for i, url in enumerate(urls)],
            )
            self.conn.execute(
                """
                INSERT INTO indexing_recovery_handoffs
                    (source_attempt_id, successor_attempt_id, snapshot_hash,
                     successor_period, successor_hash, transferred_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source_attempt_id, child_id, snapshot_hash, period, content_hash, now),
            )
            updated = self.conn.execute(
                """
                UPDATE sends SET status = 'recovery_transferred'
                WHERE kind = ? AND property_id = ? AND period = ? AND content_hash = ?
                  AND sent_at = ? AND channel = 'write' AND status = 'unknown_outcome'
                """,
                (kind, property_id, source["period"], source["content_hash"], source["claimed_at"]),
            )
            if updated.rowcount != 1:
                raise ValueError("source claim changed during transfer")
            return "claimed"

    def get_indexing_recovery_handoff(self, attempt_id: int) -> JsonObject | None:
        row = self.conn.execute(
            "SELECT * FROM indexing_recovery_handoffs WHERE source_attempt_id = ?", (attempt_id,)
        ).fetchone()
        return None if row is None else _row_to_dict(row)

    def get_indexing_recovery_predecessor(self, attempt_id: int) -> JsonObject | None:
        row = self.conn.execute(
            "SELECT * FROM indexing_recovery_handoffs WHERE successor_attempt_id = ?", (attempt_id,)
        ).fetchone()
        return None if row is None else _row_to_dict(row)

    def mark_provider_write_unknown(
        self, kind: str, property_id: str, period: str, content_hash: str
    ) -> bool:
        """Persist ambiguity without deleting the claim or the original payload binding."""
        with self._write_tx():
            cursor = self.conn.execute(
                """
                UPDATE sends SET status = 'unknown_outcome'
                WHERE kind = ? AND property_id = ? AND period = ?
                  AND content_hash = ? AND channel = 'write' AND status = 'pending'
                """,
                (kind, property_id, period, content_hash),
            )
        return cursor.rowcount == 1

    def list_provider_writes(
        self, *, unresolved_only: bool = True, limit: int = 100, offset: int = 0
    ) -> list[JsonObject]:
        """List local write claims; never infer a provider receipt."""
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError("limit must be 1..500 and offset nonnegative")
        rows = self.conn.execute(
            """
            SELECT kind, property_id, period, content_hash, sent_at, status
            FROM sends WHERE channel = 'write'
              AND (? = 0 OR status NOT IN ('sent', 'failed_safe', 'recovery_transferred'))
            ORDER BY sent_at DESC, kind, property_id, period, content_hash
            LIMIT ? OFFSET ?
            """,
            (int(unresolved_only), limit, offset),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def reconcile_provider_write(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        *,
        expected_claimed_at: str,
        expected_status: str,
        resolution: str,
        evidence_ref: str,
        workers_stopped: bool = False,
    ) -> int:
        """Record an operator-attested resolution, never a provider verification.

        All write workers must have been stopped and the operator must have positive
        evidence of the entire operation's outcome. Mere absence is not proof.
        Compare-and-swap binds the resolution to the observed attempt, not just its key.
        Partial or still ambiguous effects must remain unresolved.
        """
        if not workers_stopped:
            raise ValueError("stop all write workers before reconciliation")
        if self._batch_depth:
            raise ValueError("reconciliation requires its own committed transaction")
        if resolution not in {"confirmed_applied", "confirmed_not_applied"}:
            raise ValueError("invalid reconciliation resolution")
        if expected_status not in {"pending", "unknown_outcome"}:
            raise ValueError("only an unresolved claim can be reconciled")
        if not evidence_ref.strip() or len(evidence_ref) > 512:
            raise ValueError("provide a nonsecret evidence reference of 1..512 characters")
        status = "sent" if resolution == "confirmed_applied" else "failed_safe"
        now = utc_now().isoformat(timespec="microseconds")
        with self.atomic():
            predecessor = self.conn.execute(
                """
                SELECT 1 FROM indexing_attempts a JOIN indexing_recovery_handoffs h
                    ON h.successor_attempt_id = a.id
                WHERE a.kind = ? AND a.property_id = ? AND a.period = ?
                  AND a.content_hash = ? AND a.claimed_at = ? LIMIT 1
                """,
                (kind, property_id, period, content_hash, expected_claimed_at),
            ).fetchone()
            if predecessor is not None:
                raise ValueError("linked recovery requires item evidence and attempt settlement")
            settlement = self.conn.execute(
                """
                SELECT 1 FROM indexing_attempts a JOIN indexing_recovery_settlements r
                    ON r.attempt_id = a.id
                WHERE a.kind = ? AND a.property_id = ? AND a.period = ?
                  AND a.content_hash = ? AND a.claimed_at = ? LIMIT 1
                """,
                (kind, property_id, period, content_hash, expected_claimed_at),
            ).fetchone()
            if settlement is not None:
                raise ValueError(
                    "sealed recovery settlement exists; whole-operation release disabled"
                )
            item_audit = self.conn.execute(
                """
                SELECT 1 FROM indexing_attempts a JOIN indexing_item_reconciliations r
                    ON r.attempt_id = a.id
                WHERE a.kind = ? AND a.property_id = ? AND a.period = ?
                  AND a.content_hash = ? AND a.claimed_at = ? LIMIT 1
                """,
                (kind, property_id, period, content_hash, expected_claimed_at),
            ).fetchone()
            if item_audit is not None:
                raise ValueError("item reconciliation exists; whole-operation release is disabled")
            contradictory = self.conn.execute(
                """
                SELECT 1 FROM indexing_attempts a JOIN indexing_attempt_items i
                  ON i.attempt_id = a.id
                WHERE a.kind = ? AND a.property_id = ? AND a.period = ?
                  AND a.content_hash = ? AND a.claimed_at = ?
                  AND ((? = 'confirmed_not_applied' AND i.status IN ('accepted','already_queued'))
                    OR (? = 'confirmed_applied' AND i.status = 'planned'))
                LIMIT 1
                """,
                (
                    kind,
                    property_id,
                    period,
                    content_hash,
                    expected_claimed_at,
                    resolution,
                    resolution,
                ),
            ).fetchone()
            if contradictory is not None:
                raise ValueError("whole-operation resolution contradicts indexing attempt evidence")
            cursor = self.conn.execute(
                """
                UPDATE sends SET status = ?, sent_at = ?
                WHERE kind = ? AND property_id = ? AND period = ? AND content_hash = ?
                  AND channel = 'write' AND status = ? AND sent_at = ?
                """,
                (
                    status,
                    now,
                    kind,
                    property_id,
                    period,
                    content_hash,
                    expected_status,
                    expected_claimed_at,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("claim changed or does not exist; inspect ledger again")
            audit = self.conn.execute(
                """
                INSERT INTO write_reconciliations
                    (kind, property_id, period, content_hash, claimed_at, previous_status,
                     resolution, evidence_ref, reconciled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    property_id,
                    period,
                    content_hash,
                    expected_claimed_at,
                    expected_status,
                    resolution,
                    evidence_ref.strip(),
                    now,
                ),
            )
            return int(audit.lastrowid or 0)

    def list_write_reconciliations(self, *, limit: int = 100) -> list[JsonObject]:
        """Return bounded, immutable operator reconciliation audit records."""
        if not 1 <= limit <= 500:
            raise ValueError("limit must be 1..500")
        rows = self.conn.execute(
            "SELECT * FROM write_reconciliations ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def mark_send_sent(
        self,
        kind: str,
        property_id: str,
        period: str,
        content_hash: str,
        channel: str,
        *,
        sent_at: datetime | str | None = None,
    ) -> bool:
        """Promote a ``pending`` claim to ``sent``; returns ``False`` when nothing was pending.

        Only a pending row is updated, so a completed send is never rewritten by a late retry.
        """
        with self._write_tx():
            cursor = self.conn.execute(
                """
                UPDATE sends
                SET status = 'sent', sent_at = ?
                WHERE kind = ? AND property_id = ? AND period = ?
                  AND channel = ? AND content_hash = ? AND status = 'pending'
                  AND NOT EXISTS (
                      SELECT 1 FROM indexing_attempts a JOIN indexing_attempt_items i
                        ON i.attempt_id = a.id
                      WHERE sends.channel = 'write' AND a.kind = sends.kind
                        AND a.property_id = sends.property_id AND a.period = sends.period
                        AND a.content_hash = sends.content_hash AND a.claimed_at = sends.sent_at
                        AND i.status NOT IN ('accepted', 'already_queued')
                  )
                """,
                (
                    _timestamp(sent_at, name="sent_at"),
                    kind,
                    property_id,
                    period,
                    channel,
                    content_hash,
                ),
            )
        return cursor.rowcount == 1

    def release_send(
        self, kind: str, property_id: str, period: str, content_hash: str, channel: str
    ) -> bool:
        """Drop a ``pending`` claim after a failed write; a ``sent`` row is never deleted.

        Returns ``True`` when a pending delivery claim was released. Provider writes
        require audited reconciliation instead.
        """
        if channel == "write":
            return False
        with self._write_tx():
            cursor = self.conn.execute(
                """
                DELETE FROM sends
                WHERE kind = ? AND property_id = ? AND period = ?
                  AND channel = ? AND content_hash = ? AND status = 'pending'
                """,
                (kind, property_id, period, channel, content_hash),
            )
        return cursor.rowcount == 1

    def was_sent(
        self, kind: str, property_id: str, period: str, content_hash: str, channel: str
    ) -> bool:
        """``True`` when this exact ``(kind, property, period, channel, hash)`` was recorded."""
        row = self.conn.execute(
            """
            SELECT 1
            FROM sends
            WHERE kind = ? AND property_id = ? AND period = ?
              AND channel = ? AND content_hash = ?
            LIMIT 1
            """,
            (kind, property_id, period, channel, content_hash),
        ).fetchone()
        return row is not None

    # -- indexing automation (v5) ---------------------------------------------------------------

    def ensure_indexing_state(
        self,
        provider: str,
        property_id: str,
        url: str,
        *,
        first_seen: datetime | str | None = None,
        next_check_at: datetime | str | None = None,
        detail: JsonObject | None = None,
    ) -> None:
        """Insert one queue URL when it is new; never move ``first_seen`` or overwrite state.

        A run seeds the whole queue so ``indexing status`` can count URLs that were never
        submitted. Existing rows are left untouched: the engine owns their status updates.
        """
        identity = _indexing_state_identity(provider, property_id, url)
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO indexing_state (
                    provider, property_id, url, first_seen, next_check_at, detail_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (provider, property_id, url) DO NOTHING
                """,
                (
                    *identity,
                    _timestamp(first_seen, name="first_seen"),
                    _optional_timestamp(next_check_at, name="next_check_at"),
                    None if detail is None else canonical_json(detail),
                ),
            )

    def upsert_indexing_state(
        self,
        provider: str,
        property_id: str,
        url: str,
        *,
        first_seen: datetime | str | None = None,
        last_submitted_at: datetime | str | None = None,
        last_checked_at: datetime | str | None = None,
        submit_status: str | None = None,
        index_status: str | None = None,
        coverage_state: str | None = None,
        http_status: int | None = None,
        last_crawled_at: datetime | str | None = None,
        next_check_at: datetime | str | None = None,
        detail: JsonObject | None = None,
    ) -> None:
        """Insert or update one URL's queue position.

        ``None`` means "leave the stored value alone" for every optional field. That is what
        lets a check update ``index_status`` without erasing a submission timestamp, and a
        submission update ``submit_status`` without erasing the previous coverage verdict.
        ``first_seen`` never moves once the row exists.
        """
        identity = _indexing_state_identity(provider, property_id, url)
        _require_indexing_status(submit_status, INDEXING_SUBMIT_STATUSES, name="submit_status")
        _require_indexing_status(index_status, INDEXING_INDEX_STATUSES, name="index_status")
        params = {
            "provider": identity[0],
            "property_id": identity[1],
            "url": identity[2],
            "first_seen": _timestamp(first_seen, name="first_seen"),
            "last_submitted_at": _optional_timestamp(last_submitted_at, name="last_submitted_at"),
            "last_checked_at": _optional_timestamp(last_checked_at, name="last_checked_at"),
            "submit_status": submit_status,
            "index_status": index_status,
            "coverage_state": coverage_state,
            "http_status": http_status,
            "last_crawled_at": _optional_timestamp(last_crawled_at, name="last_crawled_at"),
            "next_check_at": _optional_timestamp(next_check_at, name="next_check_at"),
            "detail_json": None if detail is None else canonical_json(detail),
        }
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO indexing_state (
                    provider, property_id, url, first_seen, last_submitted_at,
                    last_checked_at, submit_status, index_status, coverage_state,
                    http_status, last_crawled_at, next_check_at, detail_json
                )
                VALUES (
                    :provider, :property_id, :url, :first_seen, :last_submitted_at,
                    :last_checked_at,
                    COALESCE(:submit_status, 'not_submitted'),
                    COALESCE(:index_status, 'unknown'),
                    :coverage_state, :http_status, :last_crawled_at, :next_check_at,
                    :detail_json
                )
                ON CONFLICT (provider, property_id, url) DO UPDATE SET
                    last_submitted_at = COALESCE(
                        :last_submitted_at, indexing_state.last_submitted_at
                    ),
                    last_checked_at = COALESCE(
                        :last_checked_at, indexing_state.last_checked_at
                    ),
                    submit_status = COALESCE(:submit_status, indexing_state.submit_status),
                    index_status = COALESCE(:index_status, indexing_state.index_status),
                    coverage_state = COALESCE(
                        :coverage_state, indexing_state.coverage_state
                    ),
                    http_status = COALESCE(:http_status, indexing_state.http_status),
                    last_crawled_at = COALESCE(
                        :last_crawled_at, indexing_state.last_crawled_at
                    ),
                    next_check_at = COALESCE(
                        :next_check_at, indexing_state.next_check_at
                    ),
                    detail_json = COALESCE(:detail_json, indexing_state.detail_json)
                """,
                params,
            )

    def get_indexing_state(self, provider: str, property_id: str, url: str) -> JsonObject | None:
        """One stored URL state, or ``None`` when the URL has never entered a queue."""
        identity = _indexing_state_identity(provider, property_id, url)
        row = self.conn.execute(
            """
            SELECT provider, property_id, url, first_seen, last_submitted_at, last_checked_at,
                   submit_status, index_status, coverage_state, http_status, last_crawled_at,
                   next_check_at, detail_json
            FROM indexing_state
            WHERE provider = ? AND property_id = ? AND url = ?
            """,
            identity,
        ).fetchone()
        return None if row is None else _indexing_state_row(row)

    def list_indexing_state(
        self,
        *,
        provider: str | None = None,
        property_id: str | None = None,
        index_status: str | None = None,
        limit: int = 1_000,
        offset: int = 0,
    ) -> list[JsonObject]:
        """Stored URL states, ordered by provider/property/URL and always bounded."""
        _require_indexing_status(index_status, INDEXING_INDEX_STATUSES, name="index_status")
        rows = self.conn.execute(
            """
            SELECT provider, property_id, url, first_seen, last_submitted_at, last_checked_at,
                   submit_status, index_status, coverage_state, http_status, last_crawled_at,
                   next_check_at, detail_json
            FROM indexing_state
            WHERE (:provider IS NULL OR provider = :provider)
              AND (:property_id IS NULL OR property_id = :property_id)
              AND (:index_status IS NULL OR index_status = :index_status)
            ORDER BY provider, property_id, url
            LIMIT :limit OFFSET :offset
            """,
            {
                "provider": provider,
                "property_id": property_id,
                "index_status": index_status,
                "limit": max(0, int(limit)),
                "offset": max(0, int(offset)),
            },
        ).fetchall()
        return [_indexing_state_row(row) for row in rows]

    def count_indexing_state(
        self,
        *,
        provider: str | None = None,
        property_id: str | None = None,
        index_status: str | None = None,
    ) -> int:
        """Count stored URL states without loading the rows."""
        _require_indexing_status(index_status, INDEXING_INDEX_STATUSES, name="index_status")
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM indexing_state
            WHERE (:provider IS NULL OR provider = :provider)
              AND (:property_id IS NULL OR property_id = :property_id)
              AND (:index_status IS NULL OR index_status = :index_status)
            """,
            {
                "provider": provider,
                "property_id": property_id,
                "index_status": index_status,
            },
        ).fetchone()
        return 0 if row is None else int(row["total"])

    def indexing_state_counts(
        self,
        provider: str,
        property_id: str,
        *,
        stale_before: datetime | str | None = None,
    ) -> JsonObject:
        """Counts used by ``indexing status`` without loading every URL row.

        ``stale`` counts rows never checked or last checked before ``stale_before``.
        ``pending`` is every URL not known to be indexed or crawled; it is deliberately not
        reported as "not indexed", because an unchecked URL has no verdict.
        """
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN last_submitted_at IS NOT NULL THEN 1 ELSE 0 END) AS submitted,
                   SUM(CASE WHEN last_checked_at IS NOT NULL THEN 1 ELSE 0 END) AS inspected,
                   SUM(CASE WHEN index_status = 'indexed' THEN 1 ELSE 0 END) AS indexed,
                   SUM(CASE WHEN index_status = 'not_indexed' THEN 1 ELSE 0 END) AS not_indexed,
                   SUM(CASE WHEN index_status = 'crawled' THEN 1 ELSE 0 END) AS crawled,
                   SUM(CASE WHEN index_status = 'unknown' THEN 1 ELSE 0 END) AS unknown,
                   SUM(CASE WHEN last_submitted_at IS NOT NULL
                             AND index_status = 'unknown'
                        THEN 1 ELSE 0 END) AS queued,
                   SUM(CASE WHEN :stale_before IS NULL
                             OR last_checked_at IS NULL
                             OR last_checked_at < :stale_before
                        THEN 1 ELSE 0 END) AS stale
            FROM indexing_state
            WHERE provider = :provider AND property_id = :property_id
            """,
            {
                "provider": provider,
                "property_id": property_id,
                "stale_before": _optional_timestamp(stale_before, name="stale_before"),
            },
        ).fetchone()
        if row is None:
            return {
                "urls": 0,
                "submitted": 0,
                "inspected": 0,
                "indexed": 0,
                "not_indexed": 0,
                "crawled": 0,
                "unknown": 0,
                "queued": 0,
                "stale": 0,
                "pending": 0,
            }
        total = int(row["total"] or 0)
        submitted = int(row["submitted"] or 0)
        indexed = int(row["indexed"] or 0)
        crawled = int(row["crawled"] or 0)
        return {
            "urls": total,
            "submitted": submitted,
            "inspected": int(row["inspected"] or 0),
            "indexed": indexed,
            "not_indexed": int(row["not_indexed"] or 0),
            "crawled": crawled,
            "unknown": int(row["unknown"] or 0),
            "queued": int(row["queued"] or 0),
            "stale": int(row["stale"] or 0),
            "pending": max(0, total - indexed - crawled),
        }

    def insert_indexing_run(
        self,
        provider: str,
        *,
        started_at: datetime | str | None = None,
        planned: int = 0,
        submitted: int = 0,
        checked: int = 0,
        skipped: int = 0,
        quota_before: JsonObject | None = None,
        quota_after: JsonObject | None = None,
        status: str = "running",
        detail: JsonObject | None = None,
    ) -> int:
        """Append one run row and return its id; ``finish_indexing_run`` closes it."""
        _require_non_empty("provider", provider)
        with self._write_tx():
            cursor = self.conn.execute(
                """
                INSERT INTO indexing_runs (
                    started_at, provider, planned, submitted, checked, skipped,
                    quota_before_json, quota_after_json, status, detail_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _timestamp(started_at, name="started_at"),
                    provider,
                    int(planned),
                    int(submitted),
                    int(checked),
                    int(skipped),
                    None if quota_before is None else canonical_json(quota_before),
                    None if quota_after is None else canonical_json(quota_after),
                    status,
                    None if detail is None else canonical_json(detail),
                ),
            )
        run_id = cursor.lastrowid
        if run_id is None:
            raise RuntimeError("SQLite did not return an id for the indexing run")
        return int(run_id)

    def finish_indexing_run(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: datetime | str | None = None,
        planned: int | None = None,
        submitted: int | None = None,
        checked: int | None = None,
        skipped: int | None = None,
        quota_before: JsonObject | None = None,
        quota_after: JsonObject | None = None,
        detail: JsonObject | None = None,
    ) -> None:
        """Close a run row; a missing id raises ``KeyError`` instead of hiding the typo."""
        _require_non_empty("status", status)
        with self._write_tx():
            cursor = self.conn.execute(
                """
                UPDATE indexing_runs
                SET finished_at = ?,
                    status = ?,
                    planned = COALESCE(?, planned),
                    submitted = COALESCE(?, submitted),
                    checked = COALESCE(?, checked),
                    skipped = COALESCE(?, skipped),
                    quota_before_json = COALESCE(?, quota_before_json),
                    quota_after_json = COALESCE(?, quota_after_json),
                    detail_json = COALESCE(?, detail_json)
                WHERE id = ?
                """,
                (
                    _timestamp(finished_at, name="finished_at"),
                    status,
                    planned,
                    submitted,
                    checked,
                    skipped,
                    None if quota_before is None else canonical_json(quota_before),
                    None if quota_after is None else canonical_json(quota_after),
                    None if detail is None else canonical_json(detail),
                    int(run_id),
                ),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"indexing run {run_id} not found")

    def list_indexing_runs(
        self, *, provider: str | None = None, limit: int = 20
    ) -> list[JsonObject]:
        """Run history, newest first; ``quota_*`` and ``detail`` are decoded objects."""
        rows = self.conn.execute(
            """
            SELECT id, started_at, finished_at, provider, planned, submitted, checked, skipped,
                   quota_before_json, quota_after_json, status, detail_json
            FROM indexing_runs
            WHERE (:provider IS NULL OR provider = :provider)
            ORDER BY started_at DESC, id DESC
            LIMIT :limit
            """,
            {"provider": provider, "limit": max(0, int(limit))},
        ).fetchall()
        return [_indexing_run_row(row) for row in rows]

    def count_indexing_runs(self, *, provider: str | None = None) -> int:
        """Count recorded runs without loading them."""
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM indexing_runs
            WHERE (:provider IS NULL OR provider = :provider)
            """,
            {"provider": provider},
        ).fetchone()
        return 0 if row is None else int(row["total"])

    def get_quota_usage(self, provider: str, property_id: str, day: date | str, kind: str) -> int:
        """Local calls already counted for one provider/property/UTC-day/kind."""
        row = self.conn.execute(
            """
            SELECT used FROM quota_usage
            WHERE provider = ? AND property_id = ? AND day = ? AND kind = ?
            """,
            (provider, property_id, _day(day, name="day"), kind),
        ).fetchone()
        return 0 if row is None else int(row["used"])

    def reserve_local_quota(self, property_id: str, reservation: LocalQuotaReservation) -> bool:
        """Commit a conservative logical-attempt debit before any provider call.

        A failed, interrupted or ambiguous attempt retains its debit until UTC
        day rollover. This is local admission control, not provider usage evidence.
        """
        if self.path == ":memory:" or self._batch_depth:
            raise ValueError("quota admission requires an independently committed file ledger")
        with self.atomic():
            return self._reserve_local_quota(property_id, reservation)

    def _reserve_local_quota(self, property_id: str, reservation: LocalQuotaReservation) -> bool:
        if not self._batch_depth:
            raise ValueError("quota admission requires an active write transaction")
        today = utc_now().date()
        used = self.get_quota_usage(reservation.provider, property_id, today, reservation.kind)
        if used + reservation.units > reservation.limit:
            return False
        self.increment_quota_usage(
            reservation.provider, property_id, today, reservation.kind, reservation.units
        )
        return True

    def increment_quota_usage(
        self,
        provider: str,
        property_id: str,
        day: date | str,
        kind: str,
        amount: int = 1,
    ) -> int:
        """Add ``amount`` to the local counter and return the new total."""
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("amount must be a non-negative integer")
        day_value = _day(day, name="day")
        with self._write_tx():
            self.conn.execute(
                """
                INSERT INTO quota_usage (provider, property_id, day, kind, used)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (provider, property_id, day, kind) DO UPDATE SET
                    used = quota_usage.used + excluded.used
                """,
                (provider, property_id, day_value, kind, amount),
            )
        row = self.conn.execute(
            """
            SELECT used FROM quota_usage
            WHERE provider = ? AND property_id = ? AND day = ? AND kind = ?
            """,
            (provider, property_id, day_value, kind),
        ).fetchone()
        return 0 if row is None else int(row["used"])

    # -- run journal --------------------------------------------------------------------------

    def record_run(
        self,
        kind: str,
        property_id: str | None,
        status: str,
        *,
        started_at: datetime | str | None = None,
        finished_at: datetime | str | None = None,
        stats: JsonObject | None = None,
    ) -> int:
        """Append a run row and return its id. ``stats`` is stored as canonical JSON."""
        with self._write_tx():
            cursor = self.conn.execute(
                """
                INSERT INTO runs (
                    kind, property_id, started_at, finished_at, status, stats_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    property_id,
                    _timestamp(started_at, name="started_at"),
                    None if finished_at is None else _timestamp(finished_at, name="finished_at"),
                    status,
                    None if stats is None else canonical_json(stats),
                ),
            )
        run_id = cursor.lastrowid
        if run_id is None:
            raise RuntimeError("SQLite did not return an id for the recorded run")
        return int(run_id)

    # -- retention ----------------------------------------------------------------------------

    def prune_raw(self, *, before: datetime) -> int:
        """Retention entry point for on-disk raw provider archives (not yet implemented).

        Raw provider responses were never written to disk by any shipped command, so
        there is nothing to delete: this method returns ``0`` and logs that the
        ``raw_retention_days`` setting currently has no effect. Keeping the method
        (instead of removing the setting) preserves the call sites that will own
        the real implementation; claiming deletions here would be dishonest.
        """
        logger = logging.getLogger(__name__)
        logger.warning(
            "raw retention is not implemented: no raw archives are written, "
            "raw_retention_days is ignored"
        )
        return 0
