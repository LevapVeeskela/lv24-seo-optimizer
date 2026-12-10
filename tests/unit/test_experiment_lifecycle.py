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
