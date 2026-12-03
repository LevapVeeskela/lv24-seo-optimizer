"""Dataset identity, isolated observations, replay and v5 migration."""

from datetime import date
from pathlib import Path

import pytest

from lv24_seo.store.datasets import DatasetIdentity
from lv24_seo.store.db import migrate
from lv24_seo.store.repositories import Store

START = date(2026, 11, 1)
END = date(2026, 11, 7)
PROPERTY = "sc-domain:example.com"


def test_identity_is_canonical_and_context_sensitive() -> None:
    filters = [
        {"dimension": "device", "operator": "equals", "expression": "MOBILE"},
        {"dimension": "query", "operator": "contains", "expression": "A"},
    ]
    a = DatasetIdentity.gsc(
        PROPERTY,
        ("query", "page"),
        filters=filters,
        filter_lists=[{"dimension": "country", "expressions": ["FRA", "DEU"]}],
    )
    b = DatasetIdentity.gsc(
        PROPERTY,
        ("page", "query"),
        filters=filters[::-1],
        filter_lists=[{"dimension": "country", "expressions": ["DEU", "FRA"]}],
        data_state="final",
        aggregation="auto",
    )
    assert a == b
    assert a.fingerprint == b.fingerprint
    assert DatasetIdentity.gsc(PROPERTY, ("query",)).fingerprint != a.fingerprint
    assert (
        DatasetIdentity.gsc(
            PROPERTY,
            ("query", "page"),
            search_type="image",
            filters=filters,
            filter_lists=[{"dimension": "country", "expressions": ["FRA", "DEU"]}],
        ).fingerprint
        != a.fingerprint
    )
    assert (
        DatasetIdentity.gsc(PROPERTY, ("query",), filters=[filters[1]]).fingerprint
        != DatasetIdentity.gsc(
            PROPERTY, ("query",), filters=[dict(filters[1], expression="a")]
        ).fingerprint
    )
    with pytest.raises(ValueError):
        DatasetIdentity.gsc(PROPERTY, ("query", "query"))


def test_collection_replay_and_partial_refresh_are_isolated(tmp_path: Path) -> None:
    identity = DatasetIdentity.gsc(PROPERTY, ("query",))
    image = DatasetIdentity.gsc(PROPERTY, ("query",), search_type="image")
    with Store(tmp_path / "test.db") as store:

        def record(
            dataset: DatasetIdentity, rows: list[dict[str, object]], *, truncated: bool
        ) -> str:
            return store.record_gsc_collection(
                dataset_id=dataset.fingerprint,
                identity=dataset.to_dict(),
                start=START,
                end=END,
                rows=rows,
                metadata={
                    "fetched_at": "2026-11-10T12:00:00+00:00",
                    "truncated": truncated,
                    "observed_count": len(rows),
                    "row_cap": 10,
                },
            )

        baseline = [{"query": "a", "clicks": 10}, {"query": "b", "clicks": 5}]
        first = record(identity, baseline, truncated=False)
        assert record(identity, baseline, truncated=False) == first
        partial = record(identity, [{"query": "a", "clicks": 1}], truncated=True)
        other = record(image, [{"query": "a", "clicks": 99}], truncated=False)
        assert len({first, partial, other}) == 3
        assert len(store.list_gsc_collections(identity.fingerprint)) == 2
        assert len(store.list_gsc_collections(image.fingerprint)) == 1
        assert len(store.list_gsc_collections(identity.fingerprint, limit=1)) == 1
        original = store.get_gsc_collection(first)
        refreshed = store.get_gsc_collection(partial)
        image_run = store.get_gsc_collection(other)
        assert original is not None and original["rows"] == baseline
        assert original["coverage"] == "provider_limited"
        assert refreshed is not None and refreshed["rows"] == [{"query": "a", "clicks": 1}]
        assert refreshed["coverage"] == "truncated"
        assert image_run is not None and image_run["rows"][0]["clicks"] == 99
        assert store.get_gsc_collection("missing") is None


def test_v5_migration_archives_without_relabeling_or_losing_legacy(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with Store(path) as store:
        store.upsert_metric_daily(
            PROPERTY, "gsc", START, metric="clicks", value=70, accuracy="legacy_unknown_granularity"
        )
        store.upsert_metric_window(PROPERTY, "gsc", START, END, metric="clicks", value=100)
        store.upsert_metric_daily(PROPERTY, "bing", START, metric="clicks", value=5)
        store.conn.execute("DROP TABLE gsc_collections")
        store.conn.execute("DROP TABLE gsc_datasets")
        store.conn.execute("DROP TABLE gsc_legacy_metrics")
        store.conn.execute("DELETE FROM schema_migrations WHERE version = 6")
        store.conn.commit()
    with Store(path) as store:
        archived = store.conn.execute(
            "SELECT * FROM gsc_legacy_metrics ORDER BY granularity"
        ).fetchall()
        assert [(r["granularity"], r["value"], r["context"]) for r in archived] == [
            ("daily", 70, "legacy_unknown_context"),
            ("window", 100, "legacy_unknown_context"),
        ]
        assert archived[0]["accuracy"] == "legacy_unknown_granularity"
        assert store.get_metric_daily(PROPERTY, source="bing")[0]["value"] == 5
        assert store.get_metric_windows(PROPERTY, source="gsc")[0]["value"] == 100
        assert store.conn.execute("SELECT COUNT(*) FROM gsc_datasets").fetchone()[0] == 0
        assert migrate(store.conn) == []
        store.upsert_metric_window(PROPERTY, "gsc", START, END, metric="clicks", value=3)
        assert (
            store.conn.execute(
                "SELECT value FROM gsc_legacy_metrics WHERE granularity = 'window'"
            ).fetchone()[0]
            == 100
        )


def test_collection_and_projection_roll_back_together(tmp_path: Path) -> None:
    identity = DatasetIdentity.gsc(PROPERTY, ("query",))
    with Store(tmp_path / "rollback.db") as store:
        with pytest.raises(RuntimeError, match="injected"), store.atomic():
            store.record_gsc_collection(
                dataset_id=identity.fingerprint,
                identity=identity.to_dict(),
                start=START,
                end=END,
                rows=[{"query": "a", "clicks": 1}],
                metadata={"fetched_at": "2026-11-10T12:00:00+00:00"},
            )
            store.upsert_metric_window(PROPERTY, "gsc", START, END, metric="clicks", value=1)
            raise RuntimeError("injected")
        assert store.list_gsc_collections(identity.fingerprint) == []
        assert store.get_metric_windows(PROPERTY, source="gsc") == []
        assert store.conn.execute("SELECT COUNT(*) FROM gsc_datasets").fetchone()[0] == 0


def test_concurrent_exact_replay_is_idempotent(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "concurrent.db"
    identity = DatasetIdentity.gsc(PROPERTY, ("query",))
    with Store(path):
        pass

    def record() -> str:
        with Store(path) as store:
            return store.record_gsc_collection(
                dataset_id=identity.fingerprint,
                identity=identity.to_dict(),
                start=START,
                end=END,
                rows=[{"query": "a", "clicks": 10}],
                metadata={"fetched_at": "2026-11-10T12:00:00+00:00"},
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(lambda _: record(), range(2)))
    assert ids[0] == ids[1]
    with Store(path) as store:
        assert len(store.list_gsc_collections(identity.fingerprint)) == 1
