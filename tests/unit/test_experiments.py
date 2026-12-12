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


def test_experiment_archive_preview_registration_and_receipts(tmp_path):
    from lv24_seo.analysis.experiment_archive import archive_protocol, archive_result
    from lv24_seo.analysis.page_policy import encoded

    db, raw, sha, ids = fixture(tmp_path)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    root = tmp_path / "archive"
    root.mkdir()
    before = db.read_bytes()
    preview = archive_protocol(protocol, root, expected_sha256=sha)
    assert not preview["data"]["registered"] and not list(root.iterdir())
    first = archive_protocol(protocol, root, expected_sha256=sha, allow_write=True)
    again = archive_protocol(protocol, root, expected_sha256=sha, allow_write=True)
    assert first["data"]["created"] and not again["data"]["created"]
    assert not first["data"]["trusted_preregistration_timestamp"]
    registered = root / first["data"]["artifact_name"]
    assert registered.read_bytes() == raw
    report = evaluate(db, raw, sha, ids)
    receipt = archive_result(root, report)
    result_path = root / receipt["artifact_name"]
    assert receipt["created"] and result_path.read_bytes() == encoded(report)
    assert hashlib.sha256(result_path.read_bytes()).hexdigest() == receipt["result_sha256"]
    assert not archive_result(root, report)["created"]
    assert db.read_bytes() == before and protocol.read_bytes() == raw
    result_path.write_bytes(b"tampered")
    with pytest.raises(SeoError, match="collision"):
        archive_result(root, report)
    assert result_path.read_bytes() == b"tampered"
    registered.write_bytes(b"changed")
    with pytest.raises(SeoError, match="collision"):
        archive_protocol(protocol, root, expected_sha256=sha, allow_write=True)
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        archive_result(root, report)


def test_archive_cli_retains_inconclusive_and_requires_explicit_write(tmp_path):
    db, raw, sha, ids = fixture(tmp_path, missing=True)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    root = tmp_path / "archive"
    root.mkdir()
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before = db.read_bytes()
    register = [
        "report",
        "experiment-register",
        "--protocol",
        str(protocol),
        "--protocol-sha256",
        sha,
        "--archive-dir",
        str(root),
        "--json",
    ]
    runner = CliRunner()
    result = runner.invoke(app, register)
    assert result.exit_code == 0 and not list(root.iterdir())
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
    for extra in (
        ["--archive-dir", str(root)],
        ["--allow-write"],
        ["--archive-dir", str(root), "--allow-write"],
    ):
        result = runner.invoke(app, [*args, *extra])
        assert result.exit_code == 2, result.output
        assert not list(root.iterdir())
    result = runner.invoke(app, [*register, "--allow-write"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, [*args, "--archive-dir", str(root), "--allow-write"])
    assert result.exit_code == 5, result.output
    data = json.loads(result.stdout)["data"]
    assert data["verdict"] == "inconclusive"
    receipt = data["archive_receipt"]
    stored = json.loads((root / receipt["artifact_name"]).read_bytes())
    assert stored["data"]["verdict"] == "inconclusive"
    assert "archive_receipt" not in stored["data"]
    assert stored["meta"]["strict"] and stored["meta"]["truncated"]
    assert db.read_bytes() == before and len(list(root.iterdir())) == 2


def test_power_plan_known_width_and_effect_threshold(tmp_path):
    from lv24_seo.analysis.experiment_power import plan_experiment_power

    db, raw, sha, _ = fixture(tmp_path)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    before = db.read_bytes()
    result = plan_experiment_power(protocol, sha, assumed_effect=5, pair_sd=5, strict=True)
    data = result["data"]
    assert data["required_pairs_for_power"] == 22
    assert data["required_pairs_for_width"] == 25
    assert data["required_pairs"] == 25
    assert not data["planning_screen_pass"] and envelope_exit_code(result) == 5
    dep = plan_experiment_power(protocol, sha, assumed_effect=5, pair_sd=5, design_effect=4)
    assert dep["data"]["required_pairs_for_width"] == 97
    assert dep["data"]["nominal_power"] < data["nominal_power"]
    ok = plan_experiment_power(protocol, sha, assumed_effect=5, pair_sd=2, strict=True)
    assert ok["data"]["required_pairs"] == 20
    assert ok["data"]["planning_screen_pass"] and envelope_exit_code(ok) == 0
    assert not ok["data"]["automatic_actions_authorized"]
    for effect in (0, 2):
        bad = plan_experiment_power(protocol, sha, assumed_effect=effect, pair_sd=5)
        assert bad["data"]["required_pairs"] is None
        assert "assumed_effect_not_above_practical_threshold" in bad["data"]["limitations_reasons"]
    assert db.read_bytes() == before and protocol.read_bytes() == raw


def test_power_plan_bounded_and_cli(tmp_path):
    from lv24_seo.analysis.experiment_power import plan_experiment_power

    _, raw, sha, _ = fixture(tmp_path)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    args = {"assumed_effect": 5, "pair_sd": 5}
    for key, val in (
        ("pair_sd", 0),
        ("pair_sd", float("inf")),
        ("design_effect", 0.5),
        ("target_power", 1),
        ("assumed_effect", float("nan")),
    ):
        with pytest.raises(SeoError, match="finite"):
            plan_experiment_power(protocol, sha, **{**args, key: val})
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        plan_experiment_power(protocol, "0" * 64, **args)
    r = plan_experiment_power(protocol, sha, assumed_effect=2.000000001, pair_sd=5)
    assert r["data"]["required_pairs"] is None
    assert "required_pairs_exceed_reporting_bound" in r["data"]["limitations_reasons"]
    r = plan_experiment_power(protocol, sha, assumed_effect=3, pair_sd=10)
    assert r["data"]["required_pairs"] > 200
    assert "required_pairs_exceed_protocol_limit" in r["data"]["limitations_reasons"]
    cli = CliRunner().invoke(
        app,
        [
            "report",
            "experiment-power",
            "--protocol",
            str(protocol),
            "--protocol-sha256",
            sha,
            "--assumed-effect",
            "5",
            "--pair-sd",
            "5",
            "--strict",
            "--json",
        ],
    )
    assert cli.exit_code == 5, cli.output
    assert json.loads(cli.stdout)["data"] == plan_experiment_power(protocol, sha, **args)["data"]


@pytest.mark.parametrize("missing", [False, True])
def test_result_preview_binds_exact_archived_envelope(tmp_path, missing):
    from lv24_seo.analysis.experiment_archive import archive_protocol
    from lv24_seo.analysis.page_policy import encoded

    db, raw, sha, ids = fixture(tmp_path, missing=missing)
    protocol = tmp_path / "protocol.json"
    protocol.write_bytes(raw)
    root = tmp_path / "archive"
    root.mkdir()
    archive_protocol(protocol, root, expected_sha256=sha, allow_write=True)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before_db = db.read_bytes()
    before = {p.name: p.read_bytes() for p in root.iterdir()}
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
    runner = CliRunner()
    preview = runner.invoke(app, [*args, "--preview-result"])
    assert preview.exit_code == (5 if missing else 0), preview.output
    data = json.loads(preview.stdout)
    receipt = data["data"].pop("archive_preview")
    assert receipt["profile"] == "local_experiment_result_archive_preview_v1"
    assert receipt["protocol_sha256"] == sha
    assert receipt["created"] is False
    assert receipt["trusted_preregistration_timestamp"] is False
    digest = receipt["result_sha256"]
    assert digest == hashlib.sha256(encoded(data)).hexdigest()
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    write = [*args, "--archive-dir", str(root), "--allow-write"]
    for invalid in (
        [*write, "--expected-result-sha256", "0" * 64],
        [*write, "--expected-result-sha256", "not-a-digest"],
        [*write, "--preview-result"],
        [*args, "--expected-result-sha256", digest],
    ):
        response = runner.invoke(app, invalid)
        assert response.exit_code == 2, response.output
        assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    changed = list(write)
    changed[changed.index("--tracking-change") + 1] = "unknown"
    drift = runner.invoke(app, [*changed, "--expected-result-sha256", digest])
    assert drift.exit_code == 2 and "SHA-256 mismatch" in drift.output
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    for created in (True, False):
        result = runner.invoke(app, [*write, "--expected-result-sha256", digest])
        assert result.exit_code == preview.exit_code, result.output
        actual = json.loads(result.stdout)["data"]["archive_receipt"]
        assert actual["result_sha256"] == digest and actual["created"] is created
        assert (root / actual["artifact_name"]).read_bytes() == encoded(data)
    assert db.read_bytes() == before_db
    assert protocol.read_bytes() == raw
    assert len(list(root.iterdir())) == 2


def test_shared_shock_sensitivity_margin(tmp_path):
    db, raw, sha, ids = fixture(tmp_path, gain=5)
    data = evaluate(db, raw, sha, ids)["data"]
    sensitivity = data["shared_shock_sensitivity"]
    assert sensitivity["positive_verdict_robustness_margin"] == 3
    assert sensitivity["bound_estimated"] is False
    assert sensitivity["independence_verified"] is False
    assert data["automatic_actions_authorized"] is False


def test_shared_shock_sensitivity_no_positive_margin(tmp_path):
    db, raw, sha, ids = fixture(tmp_path, gain=0)
    data = evaluate(db, raw, sha, ids)["data"]
    assert data["shared_shock_sensitivity"]["positive_verdict_robustness_margin"] is None


def test_frozen_shock_bound(tmp_path):
    db, raw, _, ids = fixture(tmp_path, gain=5)
    protocol = json.loads(raw)
    protocol.update(version=2, shared_shock_bound=4)
    raw = json.dumps(protocol).encode()
    sha = hashlib.sha256(raw).hexdigest()
    data = evaluate(db, raw, sha, ids)["data"]
    assert data["verdict"] == "inconclusive"
    assert data["shared_shock_sensitivity"]["conditional_interval"] == [1, 9]
    assert data["automatic_actions_authorized"] is False
    protocol["shared_shock_bound"] = 2
    raw = json.dumps(protocol).encode()
    sha = hashlib.sha256(raw).hexdigest()
    assert evaluate(db, raw, sha, ids)["data"]["verdict"] == "observed_gain_above_mde"
