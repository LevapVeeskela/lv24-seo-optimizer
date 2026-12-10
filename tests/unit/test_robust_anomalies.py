"""Fixed long-history diagnostic and fail-closed coverage tests."""

from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.robust_anomalies import (
    _select_profile,
    _trend_forecast,
    robust_daily_anomalies,
)
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.collection_reads import read_collection_pair
from lv24_seo.store.datasets import DatasetIdentity

DAY = date(2026, 9, 1)


def pair(
    tmp_path,
    *,
    volatile=False,
    missing=False,
    capped=False,
    days=56,
    low=False,
    slope=0,
    drop=True,
    sustained=False,
):
    db = tmp_path / "seo.sqlite3"
    identity = DatasetIdentity.gsc("sc-domain:example.com", ("date",))
    rows = []
    for i in range(days + 7):
        clicks = 10 if low else 100
        if volatile and i < days:
            clicks = 50 if (i // 7) % 2 else 150
        clicks = max(0, clicks + slope * (i // 7))
        if i >= days and sustained:
            clicks = round(clicks * 0.6)
        elif i == days and drop:
            clicks = 0
        rows.append(
            {"date": (DAY + timedelta(days=i)).isoformat(), "clicks": clicks, "impressions": 1000}
        )
    old, new = rows[:days], rows[days:]
    if missing:
        old.pop(0)
    with Store(db) as store:
        ids = []
        for offset, length, part in ((0, days, old), (days, 7, new)):
            start = DAY + timedelta(days=offset)
            ids.append(
                store.record_gsc_collection(
                    dataset_id=identity.fingerprint,
                    identity=identity.to_dict(),
                    start=start,
                    end=start + timedelta(days=length - 1),
                    rows=part,
                    metadata={
                        "fetched_at": "2026-12-01T00:00:00Z",
                        "row_cap": 100,
                        "observed_count": len(part),
                        "truncated": capped,
                        "response_aggregation": "byProperty",
                    },
                )
            )
    return read_collection_pair(db, *ids)


def test_strong_effect_and_no_automatic_alerts(tmp_path):
    p = robust_daily_anomalies(*pair(tmp_path), strict=True)
    assert p["data"]["alerts"] == 1
    assert p["data"]["scored_cells"] == 14
    assert p["data"]["automatic_alerts_authorized"] is False
    assert envelope_exit_code(p) == 0


@pytest.mark.parametrize("kind", ["volatile", "missing", "capped", "low"])
def test_abstention_unknown_and_low_volume(tmp_path, kind):
    p = robust_daily_anomalies(*pair(tmp_path, **{kind: True}), strict=True)
    assert p["data"]["alerts"] == 0
    assert p["data"]["scored_cells"] < 14
    assert envelope_exit_code(p) == 5
    states = {r["state"] for r in p["data"]["observations"]}
    assert (
        "abstained" if kind == "volatile" else "low_volume" if kind == "low" else "unknown"
    ) in states


def test_wrong_history_rejected(tmp_path):
    with pytest.raises(SeoError, match="56 training days"):
        robust_daily_anomalies(*pair(tmp_path, days=28))


def test_theil_sen_forecast_exact_and_robust():
    assert _trend_forecast([100, 110, 120, 130, 140, 150, 160, 170]) == (180, 0, 10)
    assert _trend_forecast([100, 110, 120, 900, 140, 150, 160, 170]) == (180, 0, 10)


def test_trend_uses_training_only(tmp_path):
    p = robust_daily_anomalies(*pair(tmp_path, slope=10), trend=True)
    data = p["data"]
    assert data["profile"] == "weekday_theil_sen_mad_experimental_v3"
    assert data["alerts"] == 1
    assert data["automatic_alerts_authorized"] is False
    clicks = [x for x in data["observations"] if x["metric"] == "clicks"]
    assert all(x["expected"] == 180 and x["weekly_slope"] == 10 for x in clicks)
    assert clicks[0]["state"] == "alert"
    assert all(x["state"] == "within_threshold" for x in clicks[1:])


def test_trend_nonpositive_forecast_abstains(tmp_path):
    # Training weekday values 100, 86, ..., 2 extrapolate to -12.
    p = robust_daily_anomalies(*pair(tmp_path, slope=-14, drop=False), trend=True, strict=True)
    assert all(
        x["reason"] == "nonpositive_trend_forecast"
        for x in p["data"]["observations"]
        if x["metric"] == "clicks"
    )
    assert envelope_exit_code(p) == 5


@pytest.mark.parametrize("kind", ["missing", "capped", "low"])
def test_trend_preserves_fail_closed_evidence(tmp_path, kind):
    p = robust_daily_anomalies(*pair(tmp_path, **{kind: True}), trend=True, strict=True)
    assert p["data"]["scored_cells"] < 14
    assert envelope_exit_code(p) == 5
    assert not p["data"]["automatic_alerts_authorized"]


def test_weekly_distinguishes_single_day_and_sustained_drop(tmp_path):
    a = tmp_path / "single"
    a.mkdir()
    b = tmp_path / "sustained"
    b.mkdir()
    isolated = robust_daily_anomalies(*pair(a), weekly=True)
    persistent = robust_daily_anomalies(*pair(b, sustained=True), weekly=True)
    assert isolated["data"]["alerts"] == 1
    assert isolated["data"]["weekly"]["alerts"] == 0
    assert persistent["data"]["weekly"]["alerts"] == 1
    clicks = persistent["data"]["weekly"]["observations"][0]
    assert clicks["expected"] == 700 and clicks["observed"] == 420
    assert clicks["threshold"] == 210 and clicks["state"] == "alert"
    assert not persistent["data"]["automatic_alerts_authorized"]


def test_weekly_trend_forecast(tmp_path):
    data = robust_daily_anomalies(*pair(tmp_path, slope=10, drop=False), weekly=True, trend=True)[
        "data"
    ]
    clicks = data["weekly"]["observations"][0]
    assert clicks["expected"] == 1260 and clicks["weekly_slope"] == 70
    assert clicks["state"] == "within_threshold"


@pytest.mark.parametrize("kind", ["missing", "capped", "low", "volatile"])
def test_weekly_abstention_and_strict(tmp_path, kind):
    p = robust_daily_anomalies(*pair(tmp_path, **{kind: True}), weekly=True, strict=True)
    assert p["data"]["weekly"]["scored_cells"] < 2
    assert p["data"]["weekly"]["alerts"] == 0
    assert envelope_exit_code(p) == 5


def test_weekly_opt_in_leaves_daily_observations_unchanged(tmp_path):
    evidence = pair(tmp_path)
    a = robust_daily_anomalies(*evidence)
    b = robust_daily_anomalies(*evidence, weekly=True)
    assert "weekly" not in a["data"]
    assert a["data"]["observations"] == b["data"]["observations"]


@pytest.mark.parametrize(
    ("values", "selected"),
    [
        ([100] * 8, "median"),
        ([100, 110, 120, 130, 140, 150, 160, 170], "theil_sen"),
        ([150, 50, 150, 50, 150, 50, 150, 50], "median"),
        ([100, 86, 72, 58, 44, 30, 16, 2], "theil_sen"),
    ],
)
def test_training_only_selector(values, selected):
    p = _select_profile(values)
    assert p["selected"] == selected and p["validation_folds"] == 3


def test_adaptive_holdout_cannot_select_profile(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    x = robust_daily_anomalies(*pair(a, slope=10, drop=False), adaptive=True, weekly=True)
    y = robust_daily_anomalies(*pair(b, slope=10, sustained=True), adaptive=True, weekly=True)
    for section in ("daily", "weekly"):
        xs = (
            x["data"]["observations"] if section == "daily" else x["data"]["weekly"]["observations"]
        )
        ys = (
            y["data"]["observations"] if section == "daily" else y["data"]["weekly"]["observations"]
        )
        assert [r["profile_selection"] for r in xs] == [r["profile_selection"] for r in ys]
        assert [r["expected"] for r in xs] == [r["expected"] for r in ys]
        assert all(
            r["profile_selection"]["selected"]
            == ("theil_sen" if r["metric"] == "clicks" else "median")
            for r in xs
        )
    assert x["data"]["alerts"] == 0 and y["data"]["alerts"] == 7
    assert y["data"]["weekly"]["alerts"] == 1
    assert not x["data"]["selection_policy"]["model_promotion_authorized"]


@pytest.mark.parametrize("kind", ["missing", "capped", "low", "volatile"])
def test_adaptive_preserves_incomplete_evidence(tmp_path, kind):
    p = robust_daily_anomalies(
        *pair(tmp_path, **{kind: True}), adaptive=True, weekly=True, strict=True
    )
    assert envelope_exit_code(p) == 5
    assert not p["data"]["automatic_alerts_authorized"]
    assert p["data"]["weekly"]["scored_cells"] < 2


def test_adaptive_no_posthoc_fallback(tmp_path):
    evidence = pair(tmp_path, slope=-14, drop=False)
    p = robust_daily_anomalies(*evidence, adaptive=True, weekly=True, strict=True)
    assert envelope_exit_code(p) == 5
    clicks = [r for r in p["data"]["observations"] if r["metric"] == "clicks"]
    assert all(
        r["profile_selection"]["selected"] == "theil_sen"
        and r["reason"] == "nonpositive_trend_forecast"
        for r in clicks
    )
    with pytest.raises(SeoError, match="mutually exclusive"):
        robust_daily_anomalies(*evidence, adaptive=True, trend=True)


def test_adaptive_cli_read_only(tmp_path):
    old, new = pair(tmp_path, slope=10)
    db = tmp_path / "seo.sqlite3"
    before = db.read_bytes()
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n')
    args = [
        "report",
        "robust-anomalies",
        "--previous",
        old["collection_id"],
        "--current",
        new["collection_id"],
        "--config",
        str(cfg),
        "--adaptive",
        "--weekly",
        "--strict",
        "--json",
    ]
    runner = CliRunner()
    r = runner.invoke(app, args)
    assert r.exit_code == 0, r.output
    import json

    p = json.loads(r.stdout)
    assert p["data"]["profile"] == "weekday_adaptive_mad_experimental_v4"
    assert p["data"]["weekly"]["profile"] == "weekly_adaptive_mad_v1"
    assert runner.invoke(app, [*args, "--trend"]).exit_code == 2
    assert db.read_bytes() == before
