"""Fixed matched experiment validation, synthetic outcomes and read-only CLI."""

import hashlib
import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.experiments import CONFOUNDERS, evaluate_experiment, load_protocol
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store
from lv24_seo.store.collection_reads import read_collection_triplet
from lv24_seo.store.datasets import DatasetIdentity

DAY = date(2026, 10, 1)
CLEAR = dict.fromkeys(CONFOUNDERS, "clear")


def fixture(tmp_path, *, gain=5, pretrend=0, missing=False, cap=False, n=20):
    db = tmp_path / "seo.sqlite3"
    identity = DatasetIdentity.gsc("sc-domain:example.com", ("page",))
    pairs = [
        {"treatment": f"https://example.com/t/{i}", "control": f"https://example.com/c/{i}"}
        for i in range(n)
    ]
    protocol = {
        "version": 1,
        "hypothesis": "Improve treatment snippets",
        "dataset_id": identity.fingerprint,
        "pre1_start": DAY.isoformat(),
        "window_days": 7,
        "metric": "clicks_per_page_day",
        "direction": "increase",
        "mde": 2,
        "max_pretrend": 0.5,
        "pairs": pairs,
        "stopping_rule": "fixed_three_windows_no_early_stop",
    }
    raw = json.dumps(protocol).encode()
    sha = hashlib.sha256(raw).hexdigest()
    ids = []
    with Store(db) as store:
        for i in range(3):
            rows = []
            for j, pair in enumerate(pairs):
                common = 20 + j + i * 2
                effect = gain[j] if isinstance(gain, list) else gain
                t = common + (pretrend if i >= 1 else 0) + (effect if i == 2 else 0)
                for role, value in (("treatment", t), ("control", common)):
                    if missing and i == 2 and j == 0 and role == "treatment":
                        continue
                    rows.append({"page": pair[role], "clicks": value * 7, "impressions": 1000})
            start = DAY + timedelta(days=i * 7)
            ids.append(
                store.record_gsc_collection(
                    dataset_id=identity.fingerprint,
                    identity=identity.to_dict(),
                    start=start,
                    end=start + timedelta(days=6),
                    rows=rows,
                    metadata={
                        "fetched_at": "2026-12-01T00:00:00Z",
                        "row_cap": 1000,
                        "observed_count": len(rows),
                        "truncated": cap and i == 2,
                        "response_aggregation": "byPage",
                    },
                )
            )
    return db, raw, sha, ids


def evaluate(db, raw, sha, ids, confounders=CLEAR):
    return evaluate_experiment(
        load_protocol(raw, sha),
        sha,
        read_collection_triplet(db, ids),
        confounders=confounders,
        strict=True,
    )


@pytest.mark.parametrize(
    ("gain", "verdict"),
    [
        (5, "observed_gain_above_mde"),
        (0, "observed_gain_below_mde"),
        (-5, "observed_gain_below_mde"),
    ],
)
def test_known_effect_and_null(tmp_path, gain, verdict):
    p = evaluate(*fixture(tmp_path, gain=gain))
    assert p["data"]["effect_mean"] == gain
    assert p["data"]["effect_bootstrap95"] == [gain, gain]
    assert p["data"]["verdict"] == verdict
    assert p["data"]["automatic_actions_authorized"] is False
    assert envelope_exit_code(p) == 0


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"pretrend": 3}, "pretrend_equivalence_not_established"),
        ({"missing": True}, "missing_declared_pairs"),
        ({"cap": True}, "capped_collection"),
        ({"n": 5}, "insufficient_pairs"),
    ],
)
def test_inconclusive_gates(tmp_path, kwargs, reason):
    p = evaluate(*fixture(tmp_path, **kwargs))
    assert p["data"]["verdict"] == "inconclusive"
    assert reason in p["data"]["limitations_reasons"]
    assert envelope_exit_code(p) == 5


def test_unknown_confounder_not_clear(tmp_path):
    p = evaluate(*fixture(tmp_path), confounders={**CLEAR, "concurrent_release": "unknown"})
    assert p["data"]["verdict"] == "inconclusive"
    assert "confounders_not_cleared" in p["data"]["limitations_reasons"]


def test_protocol_hash_and_overlap(tmp_path):
    db, raw, sha, ids = fixture(tmp_path)
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        load_protocol(raw, "0" * 64)
    obj = json.loads(raw)
    obj["pairs"][1]["control"] = obj["pairs"][0]["treatment"]
    bad = json.dumps(obj).encode()
    with pytest.raises(SeoError):
        load_protocol(bad, hashlib.sha256(bad).hexdigest())
    with pytest.raises(SeoError, match="window"):
        evaluate(db, raw, sha, ids[::-1])
    with pytest.raises(SeoError, match="distinct"):
        read_collection_triplet(db, [ids[0]] * 3)


def test_cli_read_only(tmp_path):
    db, raw, sha, ids = fixture(tmp_path)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before = db.read_bytes()
    args = [
        "report",
        "seo-experiment",
        "--protocol",
        str(protocol),
        "--protocol-sha256",
        sha,
        "--pre1",
        ids[0],
        "--pre2",
        ids[1],
        "--post",
        ids[2],
        "--config",
        str(cfg),
        "--strict",
        "--json",
    ]
    for key in CONFOUNDERS:
        args.extend(["--" + key.replace("_", "-"), "clear"])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == evaluate(db, raw, sha, ids)["data"]
    assert db.read_bytes() == before
    assert protocol.read_bytes() == raw


def test_heterogeneous_effect_interval_is_inconclusive(tmp_path):
    p = evaluate(*fixture(tmp_path, gain=[-20, 20] * 10))
    assert p["data"]["effect_mean"] == 0
    assert "interval_too_wide" in p["data"]["limitations_reasons"]
    assert p["data"]["verdict"] == "inconclusive"
    assert envelope_exit_code(p) == 5
