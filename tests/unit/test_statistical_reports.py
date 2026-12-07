"""Hermetic tests for stored statistical reports and their explicit limitations."""

import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.statistical_reports import daily_anomalies, query_statistics
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.collection_reads import read_collection_pair
from lv24_seo.store.datasets import DatasetIdentity

SITE = "https://example.com"
D = date(2026, 11, 1)


def record(store, rows, start, days, *, daily=False, truncated=False, cap=100, **kw):
    identity = DatasetIdentity.gsc(
        "sc-domain:example.com", ("date",) if daily else ("page", "query"), **kw
    )
    return store.record_gsc_collection(
        dataset_id=identity.fingerprint,
        identity=identity.to_dict(),
        start=start,
        end=start + timedelta(days=days - 1),
        rows=rows,
        metadata={
            "fetched_at": "2026-12-01T00:00:00Z",
            "row_cap": cap,
            "observed_count": len(rows),
            "truncated": truncated,
            "response_aggregation": "byProperty" if daily else "byPage",
        },
    )


def row(q, page, position, clicks, n=1000):
    return {
        "query": q,
        "page": SITE + page,
        "position": position,
        "clicks": clicks,
        "impressions": n,
    }


def make_pair(tmp_path, old, new, *, daily=False, **kw):
    db = tmp_path / "seo.sqlite3"
    days = 28 if daily else 7
    with Store(db) as store:
        a = record(store, old, D, days, daily=daily)
        b = record(store, new, D + timedelta(days=days), 7, daily=daily, **kw)
    return db, a, b, read_collection_pair(db, a, b)


def train():
    return [row("a", "/a", 1, 500), row("b", "/b", 2, 300), row("c", "/c", 3, 200)]


def test_monotone_heldout_and_negative_result(tmp_path):
    old = train()
    db, a, b, pair = make_pair(tmp_path, old, old)
    p = query_statistics(*pair, strict=True)
    data = p["data"]
    rates = [r["adaptive_ctr"] for r in data["curve"]]
    assert rates == sorted(rates, reverse=True)
    assert data["evaluation"]["adaptive_lower_brier"] is True
    assert data["evaluation"]["promotion_authorized"] is False
    assert data["evaluation"]["heldout_impressions"] == 3000
    assert envelope_exit_code(p) == 0
    before = db.read_bytes()
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "report",
            "query-statistics",
            "--previous",
            a,
            "--current",
            b,
            "--config",
            str(cfg),
            "--strict",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == data
    assert db.read_bytes() == before
    with Store(db) as store:
        c = record(
            store,
            [row("a", "/a", 1, 280), row("b", "/b", 2, 150), row("c", "/c", 3, 110)],
            D + timedelta(days=7),
            7,
        )
    loss = query_statistics(*read_collection_pair(db, a, c))["data"]["evaluation"]
    assert loss["adaptive_lower_brier"] is False


def test_observed_leader_switch_and_gap(tmp_path):
    old = [*train(), row("x", "/one", 1, 400, 800), row("x", "/two", 1, 100, 200)]
    new = [*train(), row("x", "/one", 1, 10, 200), row("x", "/two", 1, 20, 800)]
    _, _, _, pair = make_pair(tmp_path, old, new)
    data = query_statistics(*pair)["data"]
    item = data["page_competition"][0]
    assert item["observed_leader_changed"] is True
    assert item["top_pages"][0]["observed_share"] == 0.8
    assert data["ctr_gap_candidates"][0]["page"] == SITE + "/two"


def test_new_page_unknown_switch_and_unscored(tmp_path):
    _, _, _, pair = make_pair(tmp_path, train(), [*train(), row("a", "/other", 30, 10, 1000)])
    p = query_statistics(*pair, strict=True)
    assert p["data"]["page_competition"][0]["observed_leader_changed"] is None
    assert p["data"]["evaluation"]["unscored_holdout_impressions"] == 1000
    assert envelope_exit_code(p) == 5


@pytest.mark.parametrize(
    "kind", ["duplicate", "bad_clicks", "bad_position", "wrong_context", "tampered"]
)
def test_invalid_evidence(tmp_path, kind):
    rows = train()
    kw = {}
    if kind == "duplicate":
        rows.append(rows[0].copy())
    if kind == "bad_clicks":
        rows[0]["clicks"] = 1001
    if kind == "bad_position":
        rows[0]["position"] = 0
    if kind == "wrong_context":
        kw["search_type"] = "image"
    _, _, _, pair = make_pair(tmp_path, train(), rows, **kw)
    if kind == "tampered":
        pair[1]["rows"][0]["clicks"] = 10
    with pytest.raises(SeoError):
        query_statistics(*pair)


def dates(start, days):
    return [
        {"date": (start + timedelta(days=i)).isoformat(), "clicks": 100, "impressions": 1000}
        for i in range(days)
    ]


def test_seasonal_injection_and_no_false_alerts(tmp_path):
    old = dates(D, 28)
    new = dates(D + timedelta(days=28), 7)
    new[3]["clicks"] = 10
    _, _, _, pair = make_pair(tmp_path, old, new, daily=True)
    p = daily_anomalies(*pair, strict=True)
    assert p["data"]["alerts"] == 1
    alerts = [r for r in p["data"]["observations"] if r["state"] == "alert"]
    assert alerts[0]["delta"] == -90
    assert envelope_exit_code(p) == 0


@pytest.mark.parametrize("missing", ["history", "current", "cap"])
def test_missing_or_capped_days_unknown(tmp_path, missing):
    old = dates(D, 28)
    new = dates(D + timedelta(days=28), 7)
    if missing == "history":
        old.pop(0)
    if missing == "current":
        new.pop(0)
    _, _, _, pair = make_pair(tmp_path, old, new, daily=True, truncated=missing == "cap")
    p = daily_anomalies(*pair, strict=True)
    assert p["data"]["alerts"] == 0
    assert any(r["state"] == "unknown" for r in p["data"]["observations"])
    assert envelope_exit_code(p) == 5


def test_catalog_profiles_separate_datasets(tmp_path):
    from lv24_seo.store.collection_reads import list_page_collection_metadata

    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        a = record(store, train(), D, 7)
        b = record(store, dates(D, 28), D, 28, daily=True)
    before = db.read_bytes()
    assert list_page_collection_metadata(db)["data"]["collections"] == []
    assert [
        r["collection_id"]
        for r in list_page_collection_metadata(db, profile="query-page")["data"]["collections"]
    ] == [a]
    assert [
        r["collection_id"]
        for r in list_page_collection_metadata(db, profile="daily")["data"]["collections"]
    ] == [b]
    assert db.read_bytes() == before
    with pytest.raises(SeoError):
        list_page_collection_metadata(db, profile="invalid")
