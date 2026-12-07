"""Refuse unsupported future schema before bootstrapping or migrating."""

from __future__ import annotations

import hashlib
import sqlite3

import pytest

from lv24_seo.store import STORE_UNAVAILABLE, Store, StoreError, connect, initialize
from lv24_seo.store.db import SCHEMA_VERSION, migrate


def _future(conn):
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
        "description TEXT, applied_at TEXT)"
    )
    conn.execute(
        "INSERT INTO schema_migrations VALUES (?, ?, ?)", (SCHEMA_VERSION + 1, "future", "future")
    )
    conn.execute("CREATE TABLE future_data (payload TEXT)")
    conn.execute("INSERT INTO future_data VALUES ('synthetic')")
    conn.commit()


@pytest.mark.parametrize("operation", ["connect", "store"])
def test_future_database_refused_without_file_mutation(tmp_path, operation):
    path = tmp_path / "future.db"
    conn = sqlite3.connect(path)
    _future(conn)
    conn.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(StoreError) as exc:
        (connect if operation == "connect" else Store)(path)
    assert exc.value.code == STORE_UNAVAILABLE
    assert exc.value.detail["schema_version"] == SCHEMA_VERSION + 1
    assert not exc.value.retryable
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert not list(tmp_path.glob("future.db-*"))


@pytest.mark.parametrize("operation", [initialize, migrate])
def test_direct_bootstrap_and_migration_refuse_future_ledger(operation):
    conn = sqlite3.connect(":memory:")
    try:
        _future(conn)
        before = list(conn.iterdump())
        with pytest.raises(StoreError) as exc:
            operation(conn)
        assert exc.value.code == STORE_UNAVAILABLE
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


@pytest.mark.parametrize("kind", ["view", "negative", "text", "null", "missing_column"])
def test_invalid_ledger_refused_before_bootstrap(kind):
    conn = sqlite3.connect(":memory:")
    try:
        if kind == "view":
            conn.execute("CREATE VIEW schema_migrations AS SELECT 1 AS version")
        elif kind == "missing_column":
            conn.execute("CREATE TABLE schema_migrations (wrong_column INTEGER)")
        else:
            conn.execute(
                "CREATE TABLE schema_migrations (version, description TEXT, applied_at TEXT)"
            )
            conn.execute(
                "INSERT INTO schema_migrations VALUES (?, 'synthetic', 'synthetic')",
                ({"negative": -1, "text": "invalid", "null": None}[kind],),
            )
        conn.commit()
        before = list(conn.iterdump())
        with pytest.raises(StoreError) as exc:
            initialize(conn)
        assert exc.value.code == STORE_UNAVAILABLE
        assert list(conn.iterdump()) == before
    finally:
        conn.close()
