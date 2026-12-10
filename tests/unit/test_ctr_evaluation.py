"""Walk-forward screen uses all fixed folds and preserves negative results."""

import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.ctr_evaluation import ctr_walk_forward
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.collection_reads import read_collection_series
from lv24_seo.store.datasets import DatasetIdentity

DAY = date(2026, 10, 1)


def make_series(tmp_path, rates, *, truncate_at=None, shifted_at=None):
    db = tmp_path / "seo.sqlite3"
    identity = DatasetIdentity.gsc("sc-domain:example.com", ("query", "page"))
    ids = []
    with Store(db) as store:
        for i, rate in enumerate(rates):
            start = DAY + timedelta(days=i * 7 + (1 if shifted_at == i else 0))
            rows = [
                {
                    "query": str(j),
                    "page": f"https://example.com/{j}",
                    "clicks": clicks,
                    "impressions": 1000,
                    "position": j + 1,
                }
                for j, clicks in enumerate(rate)
            ]
            ids.append(
                store.record_gsc_collection(
                    dataset_id=identity.fingerprint,
                    identity=identity.to_dict(),
                    start=start,
                    end=start + timedelta(days=6),
                    rows=rows,
                    metadata={
                        "fetched_at": "2026-12-01T00:00:00Z",
                        "row_cap": 100,
                        "observed_count": len(rows),
                        "truncated": truncate_at == i,
                        "response_aggregation": "byPage",
                    },
                )
            )
    return db, ids


def test_all_folds_pass_screen_but_never_promote(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 5)
    before = db.read_bytes()
    collections = read_collection_series(db, ids)
    p = ctr_walk_forward(collections, strict=True)
    data = p["data"]
    assert envelope_exit_code(p) == 0
    assert data["evaluation"]["fold_count"] == 4
    assert data["evaluation"]["eligible_folds"] == 4
    assert data["evaluation"]["wins"] == 4
    assert data["evaluation"]["relative_brier_gain"] > 0.01
    assert data["evaluation"]["screen_pass"] is True
    assert data["evaluation"]["promotion_authorized"] is False
    assert [r["holdout"]["collection_id"] for r in data["folds"]] == ids[1:]
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    args = ["report", "ctr-evaluation", "--config", str(cfg), "--strict", "--json"]
    for item in ids:
        args.extend(["--collection", item])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == data
    assert db.read_bytes() == before


def test_alternating_shift_fails_screen(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200), (280, 150, 110)] * 3)
    p = ctr_walk_forward(read_collection_series(db, ids), strict=True)
    assert p["data"]["evaluation"]["eligible_folds"] == 5
    assert p["data"]["evaluation"]["screen_pass"] is False
    assert p["data"]["evaluation"]["promotion_authorized"] is False


@pytest.mark.parametrize("kind", ["low_sample", "truncated", "missing_bin"])
def test_any_ineligible_fold_prevents_screen(tmp_path, kind):
    rates = [(500, 300, 200)] * 5
    if kind == "missing_bin":
        rates[2] = (500, 300)
    elif kind == "low_sample":
        rates[2] = (500,)
    db, ids = make_series(tmp_path, rates, truncate_at=2 if kind == "truncated" else None)
    p = ctr_walk_forward(read_collection_series(db, ids), strict=True)
    assert p["data"]["evaluation"]["screen_pass"] is None
    assert p["data"]["evaluation"]["eligible_folds"] < 4
    assert envelope_exit_code(p) == 5
    assert len(p["data"]["folds"]) == 4


def test_order_duplicate_and_cumulative_size(tmp_path, monkeypatch):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 5)
    with pytest.raises(SeoError, match="distinct"):
        read_collection_series(db, [ids[0]] * 5)
    with pytest.raises(SeoError, match="adjacent"):
        ctr_walk_forward(read_collection_series(db, list(reversed(ids))))
    monkeypatch.setattr("lv24_seo.store.collection_reads.MAX_SERIES_BYTES", 100)
    with pytest.raises(SeoError, match="series exceeds"):
        read_collection_series(db, ids)


def test_period_gap_rejected(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 5, shifted_at=3)
    with pytest.raises(SeoError, match="adjacent"):
        ctr_walk_forward(read_collection_series(db, ids))


@pytest.mark.parametrize("history", [2, 3, 4])
def test_pooled_folds_use_only_prior_windows(tmp_path, history):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 8)
    before = db.read_bytes()
    collections = read_collection_series(db, ids)
    a = ctr_walk_forward(collections)
    b = ctr_walk_forward(collections, history_windows=history, strict=True)
    data = b["data"]
    assert data["history_windows"] == history
    assert data["evaluation"]["fold_count"] == 8 - history
    assert data["evaluation"]["eligible_folds"] == 8 - history
    assert not data["evaluation"]["promotion_authorized"]
    for fold in data["folds"]:
        i = fold["fold"]
        assert [x["collection_id"] for x in fold["pooled_training"]] == ids[i - history : i]
        assert fold["holdout"]["collection_id"] == ids[i]
        baseline = a["data"]["folds"][i - 1]
        assert fold["adaptive_brier"] == baseline["adaptive_brier"]
        assert fold["scored_impressions"] == baseline["scored_impressions"]
        assert fold["pooled_brier"] < fold["adaptive_brier"]
    assert db.read_bytes() == before


def test_pooled_rejects_short_history_and_capped_training(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 6, truncate_at=0)
    series = read_collection_series(db, ids)
    for invalid in (0, 5, True):
        with pytest.raises(SeoError, match="history windows"):
            ctr_walk_forward(series, history_windows=invalid)
    with pytest.raises(SeoError, match="four holdout"):
        ctr_walk_forward(series, history_windows=3)
    p = ctr_walk_forward(series, history_windows=2, strict=True)
    assert p["data"]["folds"][0]["limitations"] == ["capped_collection"]
    assert p["data"]["evaluation"]["pooled_screen_pass"] is None
    assert envelope_exit_code(p) == 5


def test_pooled_extra_support_not_used_in_paired_scores(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200), (500, 300)] + [(500, 300, 200)] * 4)
    p = ctr_walk_forward(read_collection_series(db, ids), history_windows=2)
    fold = p["data"]["folds"][0]
    assert fold["pooled_only_supported_impressions"] == 1000
    assert fold["scored_impressions"] == 2000
    assert fold["unscored_impressions"] == 1000 and not fold["eligible"]
    assert p["data"]["evaluation"]["pooled_screen_pass"] is None


def test_pooled_cli_matches_library(tmp_path):
    db, ids = make_series(tmp_path, [(500, 300, 200)] * 6)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before = db.read_bytes()
    args = [
        "report",
        "ctr-evaluation",
        "--config",
        str(cfg),
        "--history-windows",
        "2",
        "--strict",
        "--json",
    ]
    for ident in ids:
        args.extend(["--collection", ident])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert (
        json.loads(result.stdout)["data"]
        == ctr_walk_forward(read_collection_series(db, ids), history_windows=2, strict=True)["data"]
    )
    assert db.read_bytes() == before
