"""Read-only local lifecycle, including retained negative evaluations."""

import copy
import hashlib

import pytest
from test_experiments import CLEAR, evaluate, fixture
from typer.testing import CliRunner

from lv24_seo.analysis import experiment_lifecycle as lifecycle
from lv24_seo.analysis.experiment_archive import archive_protocol, archive_result
from lv24_seo.analysis.page_policy import encoded
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError


@pytest.fixture
def archive(tmp_path):
    db, raw, sha, ids = fixture(tmp_path)
    root = tmp_path / "archive"
    root.mkdir()
    path = tmp_path / "protocol.json"
    path.write_bytes(raw)
    archive_protocol(path, root, expected_sha256=sha, allow_write=True)
    return root, db, raw, sha, ids


def snapshot(root):
    return {f.name: f.read_bytes() for f in root.iterdir()}


def test_lifecycle_does_not_select_outcomes(archive):
    root, db, raw, sha, ids = archive
    before = db.read_bytes()

    def status():
        return lifecycle.inspect_experiment(root, sha, strict=True)

    p = status()
    assert p["data"]["state"] == "registered" and envelope_exit_code(p) == 5
    positive = evaluate(db, raw, sha, ids)
    receipt = archive_result(root, positive)
    p = status()
    assert p["data"]["state"] == "evaluated" and envelope_exit_code(p) == 0
    assert p["data"]["results"][0]["result_sha256"] == receipt["result_sha256"]
    assert not archive_result(root, positive)["created"]
    negative = evaluate(db, raw, sha, ids, {**CLEAR, "algorithm_change": "unknown"})
    receipt2 = archive_result(root, negative)
    prior = snapshot(root)
    p = status()
    assert p["data"]["state"] == "multiple_results" and envelope_exit_code(p) == 5
    assert p["data"]["result_count"] == 2 and p["data"]["selected_result_sha256"] is None
    assert {r["result_sha256"] for r in p["data"]["results"]} == {
        receipt["result_sha256"],
        receipt2["result_sha256"],
    }
    assert {r["verdict"] for r in p["data"]["results"]} == {
        "inconclusive",
        "observed_gain_above_mde",
    }
    assert not p["data"]["automatic_actions_authorized"]
    assert not p["data"]["trusted_preregistration_timestamp"]
    cli = CliRunner().invoke(
        app,
        [
            "report",
            "experiment-status",
            "--archive-dir",
            str(root),
            "--protocol-sha256",
            sha,
            "--strict",
            "--json",
        ],
    )
    assert cli.exit_code == 5, cli.output
    import json

    assert json.loads(cli.stdout)["data"] == p["data"]
    assert snapshot(root) == prior and db.read_bytes() == before


def test_single_inconclusive_is_not_success(archive):
    root, db, raw, sha, ids = archive
    archive_result(root, evaluate(db, raw, sha, ids, {**CLEAR, "tracking_change": "present"}))
    p = lifecycle.inspect_experiment(root, sha, strict=True)
    assert (
        p["data"]["state"] == "evaluated" and p["data"]["results"][0]["verdict"] == "inconclusive"
    )
    assert envelope_exit_code(p) == 5


@pytest.mark.parametrize(
    "damage", ["hash", "protocol", "counts", "pair", "window", "authorization", "malformed"]
)
def test_damage_refused_even_when_rehashed(archive, damage):
    root, db, raw, sha, ids = archive
    p = evaluate(db, raw, sha, ids)
    if damage == "hash":
        receipt = archive_result(root, p)
        (root / receipt["artifact_name"]).write_bytes(b"tamper")
    else:
        p = copy.deepcopy(p)
        if damage == "protocol":
            p["data"]["dataset_id"] = "0" * 64
        elif damage == "counts":
            p["data"]["counts"]["observed_pairs"] += 1
        elif damage == "pair":
            p["data"]["pairs"][0]["treatment"] = "https://example.com/other"
        elif damage == "window":
            p["data"]["windows"][0]["end"] = "2026-10-19"
        elif damage == "authorization":
            p["data"]["automatic_actions_authorized"] = True
        elif damage == "malformed":
            p["data"] = []
        data = encoded(p)
        (root / f"result-{sha}-{hashlib.sha256(data).hexdigest()}.json").write_bytes(data)
    before = snapshot(root)
    with pytest.raises(SeoError, match=r"SHA-256 mismatch|structure"):
        lifecycle.inspect_experiment(root, sha)
    assert snapshot(root) == before


def test_archive_scan_budgets_and_names(archive, monkeypatch):
    root, db, raw, sha, ids = archive
    wrong = root / f"result-{sha}-invalid.json"
    wrong.write_bytes(b"bad")
    with pytest.raises(SeoError, match="artifact name"):
        lifecycle.inspect_experiment(root, sha)
    wrong.unlink()
    archive_result(root, evaluate(db, raw, sha, ids))
    with monkeypatch.context() as m:
        m.setattr(lifecycle, "MAX_DIRECTORY_ENTRIES", 1)
        with pytest.raises(SeoError, match="entry budget"):
            lifecycle.inspect_experiment(root, sha)
    with monkeypatch.context() as m:
        m.setattr(lifecycle, "MAX_RESULTS", 0)
        with pytest.raises(SeoError, match="count budget"):
            lifecycle.inspect_experiment(root, sha)
    with monkeypatch.context() as m:
        m.setattr(lifecycle, "MAX_TOTAL_BYTES", 1)
        with pytest.raises(SeoError, match="byte limit"):
            lifecycle.inspect_experiment(root, sha)
    with pytest.raises(SeoError):
        lifecycle.inspect_experiment(root, "0" * 64)


def test_complete_all_results_and_block_writes(archive):
    root, db, raw, sha, ids = archive
    before_db = db.read_bytes()
    result = evaluate(db, raw, sha, ids)
    hashes = [archive_result(root, result)["result_sha256"]]
    negative = evaluate(db, raw, sha, ids, {**CLEAR, "tracking_change": "unknown"})
    hashes.append(archive_result(root, negative)["result_sha256"])
    options = {"decision": "completed", "reason": "review_finished", "expected_results": hashes}
    before = snapshot(root)
    preview = lifecycle.decide_experiment(root, sha, **options)["data"]
    assert not preview["recorded"] and not preview["created"]
    assert preview["result_sha256s"] == sorted(hashes)
    assert snapshot(root) == before
    for extra in ({}, {"decision_sha256": "0" * 64}):
        with pytest.raises(SeoError, match="SHA-256 mismatch"):
            lifecycle.decide_experiment(root, sha, **options, allow_write=True, **extra)
    with pytest.raises(SeoError, match="stale"):
        lifecycle.decide_experiment(root, sha, **{**options, "expected_results": hashes[:1]})
    first = lifecycle.decide_experiment(
        root, sha, **options, allow_write=True, decision_sha256=preview["decision_sha256"]
    )["data"]
    assert first["created"] and first["recorded"]
    assert not first["automatic_actions_authorized"]
    status = lifecycle.inspect_experiment(root, sha, strict=True)
    assert status["data"]["state"] == "multiple_results"
    assert status["data"]["terminal"]["decision"] == "completed"
    assert envelope_exit_code(status) == 5
    after = snapshot(root)
    retry = lifecycle.decide_experiment(
        root, sha, **options, allow_write=True, decision_sha256=preview["decision_sha256"]
    )["data"]
    assert not retry["created"] and retry["recorded"]
    with pytest.raises(SeoError, match="terminal"):
        archive_result(root, result)
    assert snapshot(root) == after and db.read_bytes() == before_db


def test_cancel_cli_requires_preview_and_rejects_conflicting_decision(archive):
    root, db, raw, sha, ids = archive
    before = snapshot(root)
    argv = [
        "report",
        "experiment-decide",
        "--archive-dir",
        str(root),
        "--protocol-sha256",
        sha,
        "--decision",
        "cancelled",
        "--reason",
        "data_unavailable",
        "--json",
    ]
    runner = CliRunner()
    r = runner.invoke(app, argv)
    assert r.exit_code == 0, r.output
    import json

    digest = json.loads(r.stdout)["data"]["decision_sha256"]
    assert snapshot(root) == before
    assert runner.invoke(app, [*argv, "--allow-write"]).exit_code == 2
    r = runner.invoke(app, [*argv, "--allow-write", "--decision-sha256", digest])
    assert r.exit_code == 0, r.output
    p = lifecycle.inspect_experiment(root, sha, strict=True)
    assert p["data"]["state"] == "registered"
    assert p["data"]["terminal"]["decision"] == "cancelled"
    assert envelope_exit_code(p) == 5
    after = snapshot(root)
    with pytest.raises(SeoError, match="different terminal"):
        lifecycle.decide_experiment(
            root, sha, decision="cancelled", reason="protocol_error", expected_results=[]
        )
    with pytest.raises(SeoError, match="terminal"):
        archive_result(root, evaluate(db, raw, sha, ids))
    assert snapshot(root) == after


def test_write_lock_and_terminal_inventory_drift(archive):
    from lv24_seo.analysis.experiment_archive import experiment_write_lock

    root, db, raw, sha, ids = archive
    result = evaluate(db, raw, sha, ids)
    receipt = archive_result(root, result)
    options = {
        "decision": "completed",
        "reason": "review_finished",
        "expected_results": [receipt["result_sha256"]],
    }
    preview = lifecycle.decide_experiment(root, sha, **options)["data"]
    with experiment_write_lock(root, sha):
        with pytest.raises(SeoError, match="write lock"):
            archive_result(root, result)
        with pytest.raises(SeoError, match="write lock"):
            lifecycle.decide_experiment(
                root, sha, **options, allow_write=True, decision_sha256=preview["decision_sha256"]
            )
    lifecycle.decide_experiment(
        root, sha, **options, allow_write=True, decision_sha256=preview["decision_sha256"]
    )
    (root / receipt["artifact_name"]).unlink()
    with pytest.raises(SeoError, match="terminal"):
        lifecycle.inspect_experiment(root, sha)


def test_cancel_after_evaluation_and_complete_without_result_refused(archive):
    root, db, raw, sha, ids = archive
    with pytest.raises(SeoError, match="invalid terminal"):
        lifecycle.decide_experiment(
            root, sha, decision="completed", reason="review_finished", expected_results=[]
        )
    archive_result(root, evaluate(db, raw, sha, ids))
    with pytest.raises(SeoError, match="stale"):
        lifecycle.decide_experiment(
            root, sha, decision="cancelled", reason="data_unavailable", expected_results=[]
        )
