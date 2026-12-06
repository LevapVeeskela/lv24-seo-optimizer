"""Content decay compares immutable exact page observations, never inferred zeros."""

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.decay import compare_page_collections
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.collection_reads import list_page_collection_metadata, read_collection_pair
from lv24_seo.store.datasets import DatasetIdentity

SITE = "https://example.com"
PROPERTY = "sc-domain:example.com"


def row(path, clicks, impressions=1000):
    return {"page": SITE + path, "clicks": clicks, "impressions": impressions}


def record(
    store,
    rows,
    *,
    current=False,
    identity=None,
    cap=100,
    truncated=False,
    aggregation="byPage",
    dates=None,
    sampled=False,
):
    identity = identity or DatasetIdentity.gsc(PROPERTY, ("page",))
    start, end = dates or (
        (date(2026, 11, 8), date(2026, 11, 14))
        if current
        else (date(2026, 11, 1), date(2026, 11, 7))
    )
    return store.record_gsc_collection(
        dataset_id=identity.fingerprint,
        identity=identity.to_dict(),
        start=start,
        end=end,
        rows=rows,
        metadata={
            "fetched_at": "2026-11-20T12:00:00+00:00",
            "truncated": truncated,
            "observed_count": len(rows),
            "row_cap": cap,
            "sampled": sampled,
            "response_aggregation": aggregation,
        },
    )


def pair(tmp_path, previous_rows, current_rows, **current_kwargs):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        p = record(store, previous_rows)
        c = record(store, current_rows, current=True, **current_kwargs)
    old, new = read_collection_pair(db, p, c)
    return old, new


def test_matched_decline_explicit_zero_and_missing_unknown(tmp_path):
    old, new = pair(
        tmp_path,
        [row("/a", 100), row("/missing", 200), row("/b", 50), row("/low", 9)],
        [row("/a", 80), row("/b", 0), row("/new", 5), row("/low", 0)],
    )
    result = compare_page_collections(old, new, strict=True)
    data = result["data"]
    assert data["counts"] == {"matched": 3, "previous_only": 1, "current_only": 1}
    assert [r["page"] for r in data["declining_pages"]] == [SITE + "/b", SITE + "/a"]
    assert data["declining_pages"][0]["click_drop_pct"] == 100
    assert data["declining_pages"][1]["click_drop_pct"] == 20
    assert data["current"]["collection_id"] == new["collection_id"]
    assert result["meta"]["complete"] is False
    assert envelope_exit_code(result) == 5


def test_provider_limited_even_when_all_keys_matched(tmp_path):
    old, new = pair(tmp_path, [row("/a", 100)], [row("/a", 81)])
    result = compare_page_collections(old, new, strict=True)
    assert result["data"]["declining_pages"] == []
    assert result["meta"]["total"] == 0
    assert result["meta"]["complete"] is False
    assert envelope_exit_code(result) == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"identity": DatasetIdentity.gsc(PROPERTY, ("query", "page"))},
        {"identity": DatasetIdentity.gsc(PROPERTY, ("page",), search_type="image")},
        {"identity": DatasetIdentity.gsc(PROPERTY, ("page",), data_state="all")},
        {
            "identity": DatasetIdentity.gsc(
                PROPERTY,
                ("page",),
                filters=[{"dimension": "country", "operator": "equals", "expression": "USA"}],
            )
        },
        {"cap": 200},
        {"aggregation": None},
        {"aggregation": "byProperty"},
        {"sampled": True},
        {"dates": (date(2026, 11, 7), date(2026, 11, 13))},
        {"dates": (date(2026, 11, 8), date(2026, 11, 15))},
        {"dates": (date(2026, 11, 9), date(2026, 11, 15))},
    ],
)
def test_incompatible_collections_rejected(tmp_path, kwargs):
    old, new = pair(tmp_path, [row("/a", 100)], [row("/a", 10)], **kwargs)
    with pytest.raises(SeoError):
        compare_page_collections(old, new)


@pytest.mark.parametrize(
    "bad_rows",
    [
        [row("/a", 1), row("/a", 2)],
        [row("/a", -1)],
        [row("/a", True)],
        [row("/a", 1.5)],
        [row("/a", 1001)],
        [{"page": "not-url", "clicks": 0, "impressions": 5}],
    ],
)
def test_invalid_or_duplicate_rows_rejected(tmp_path, bad_rows):
    old, new = pair(tmp_path, [row("/a", 100)], bad_rows)
    with pytest.raises(SeoError):
        compare_page_collections(old, new)


def test_tampered_fingerprint_rejected(tmp_path):
    old, new = pair(tmp_path, [row("/a", 100)], [row("/a", 80)])
    new["rows"][0]["clicks"] = 1
    with pytest.raises(SeoError, match="fingerprint mismatch"):
        compare_page_collections(old, new)


def test_output_limit_and_capped_inputs(tmp_path):
    old, new = pair(
        tmp_path, [row("/a", 100), row("/b", 100)], [row("/a", 0), row("/b", 10)], truncated=True
    )
    result = compare_page_collections(old, new, limit=1, strict=True)
    assert result["meta"]["total"] == 2
    assert len(result["data"]["declining_pages"]) == 1
    assert envelope_exit_code(result) == 5


def test_cli_read_only_and_missing_db(tmp_path: Path):
    db = tmp_path / "seo.sqlite3"
    config = tmp_path / "seo.toml"
    config.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    runner = CliRunner()
    args = [
        "report",
        "content-decay",
        "--previous",
        "a" * 64,
        "--current",
        "b" * 64,
        "--config",
        str(config),
        "--json",
    ]
    missing = runner.invoke(app, args)
    assert missing.exit_code == 2
    assert not db.exists()
    with Store(db) as store:
        p = record(store, [row("/a", 100)])
        c = record(store, [row("/a", 80)], current=True)
    original = db.read_bytes()
    result = runner.invoke(
        app,
        [
            "report",
            "content-decay",
            "--previous",
            p,
            "--current",
            c,
            "--config",
            str(config),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert '"lost_clicks": 20' in result.stdout
    assert db.read_bytes() == original


def test_metadata_timestamp_and_full_cap_cannot_be_mislabeled(tmp_path):
    old, new = pair(tmp_path, [row("/a", 100)], [row("/a", 80)])
    new["fetched_at"] = "2026-11-25T12:00:00+00:00"
    with pytest.raises(SeoError, match="fetch timestamp"):
        compare_page_collections(old, new)
    db = tmp_path / "cap.sqlite3"
    with Store(db) as store:
        p = record(store, [row("/a", 100)], cap=1)
        c = record(store, [row("/a", 80)], current=True, cap=1)
    old, new = read_collection_pair(db, p, c)
    with pytest.raises(SeoError, match="row cap"):
        compare_page_collections(old, new)


def test_catalog_filters_and_paginates_metadata(tmp_path: Path):
    db = tmp_path / "seo.sqlite3"
    config = tmp_path / "seo.toml"
    config.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    with Store(db) as store:
        old = record(store, [row("/a", 100)])
        new = record(store, [row("/a", 80)], current=True)
        record(store, [row("/a", 80)], identity=DatasetIdentity.gsc(PROPERTY, ("query", "page")))
        record(
            store,
            [row("/a", 80)],
            identity=DatasetIdentity.gsc(PROPERTY, ("page",), data_state="all"),
        )
        record(store, [row("/a", 80)], aggregation="byProperty")
        record(store, [row("/a", 80)], sampled=True)
    original = db.read_bytes()
    args = ["report", "collections", "--config", str(config), "--limit", "1", "--strict", "--json"]
    runner = CliRunner()
    first = runner.invoke(app, args)
    assert first.exit_code == 5, first.stdout
    envelope = json.loads(first.stdout)
    assert envelope["meta"]["total"] == 2
    assert envelope["meta"]["truncated"] is True
    item = envelope["data"]["collections"][0]
    assert item["collection_id"] in {old, new}
    assert item["row_cap"] == 100
    assert "rows" not in item and "metadata" not in item and "identity" not in item
    second = runner.invoke(app, [*args, "--offset", "1"])
    assert second.exit_code == 0, second.stdout
    assert (
        json.loads(second.stdout)["data"]["collections"][0]["collection_id"]
        == ({old, new} - {item["collection_id"]}).pop()
    )
    assert db.read_bytes() == original


def test_catalog_missing_database_is_not_empty(tmp_path: Path):
    config = tmp_path / "seo.toml"
    config.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    result = CliRunner().invoke(app, ["report", "collections", "--config", str(config), "--json"])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["ok"] is False
    assert not (tmp_path / "seo.sqlite3").exists()


def test_catalog_never_reads_metric_rows_and_is_read_only(tmp_path, monkeypatch):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        collection_id = record(store, [row("/a", 100)])
    original = db.read_bytes()
    connect = sqlite3.connect
    denied = []

    def guarded_connect(*args, **kwargs):
        assert args[0].endswith("?mode=ro")
        conn = connect(*args, **kwargs)

        def authorize(action, table, column, database, trigger):
            if action == sqlite3.SQLITE_READ and column == "rows_json":
                denied.append(column)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        return conn

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    result = list_page_collection_metadata(db)
    assert result["data"]["collections"][0]["collection_id"] == collection_id
    assert not denied
    assert db.read_bytes() == original


def test_catalog_old_schema_and_corrupt_metadata_are_unavailable(tmp_path):
    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE legacy (id INTEGER)")
    conn.close()
    before = db.read_bytes()
    with pytest.raises(SeoError, match="cannot read GSC collection catalog"):
        list_page_collection_metadata(db)
    assert db.read_bytes() == before
    db = tmp_path / "new.sqlite3"
    with Store(db) as store:
        record(store, [row("/a", 100)])
        store.conn.execute("UPDATE gsc_collections SET metadata_json = ?", ("not JSON",))
        store.conn.commit()
    with pytest.raises(SeoError, match="cannot read GSC collection catalog"):
        list_page_collection_metadata(db)


def test_catalog_empty_and_offset_are_explicit(tmp_path):
    db = tmp_path / "seo.sqlite3"
    with Store(db):
        pass
    result = list_page_collection_metadata(db, offset=5, strict=True)
    assert result["data"] == {"collections": [], "offset": 5}
    assert result["meta"]["total"] == 0
    assert result["meta"]["complete"] is False
    assert envelope_exit_code(result) == 0
    with pytest.raises(SeoError, match="pagination"):
        list_page_collection_metadata(db, limit=501)
    with pytest.raises(SeoError, match="pagination"):
        list_page_collection_metadata(db, offset=-1)
