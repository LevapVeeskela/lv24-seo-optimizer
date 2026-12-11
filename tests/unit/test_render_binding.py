"""Production crawl evidence is read-only, and only exact raw root bytes bind replay."""

import hashlib
import json
from unittest.mock import Mock

import pytest
from test_evidence_graph import A, B, fixture
from typer.testing import CliRunner

from lv24_seo.analysis.finding_lifecycle import read_finding_run
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl import render_bundle as rb
from lv24_seo.crawl import render_supervisor as rs
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_binding import CrawlReplayBinding
from lv24_seo.crawl.render_broker import ReplayBroker


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def make_broker(url=A, raw=None):
    if raw is None:
        raw = f'<html><head><link rel="canonical" href="{A}"></head><body></body></html>'.encode()
    return ReplayBroker(
        url,
        [(FetchResult(url, 200, url, {"Content-Type": "text/html"}, raw), "document", sha(raw))],
    )


def test_bound_replay_cli_read_only(tmp_path, monkeypatch):
    db, ids, _, _ = fixture(tmp_path)
    before = db.read_bytes()
    run = read_finding_run(db, ids[1])
    digest = run["evidence"]["sha256"]
    broker = make_broker()
    browser = Mock(
        return_value=rs.ReplayCapture(broker.root_html, sha(broker.root_html), rs._BROWSER)
    )
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rb, "load_bundle", lambda *a, **k: (broker, 1))
    monkeypatch.setattr(rs, "render_replay", browser)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    argv = [
        "report",
        "render-offline-replay",
        "--manifest",
        str(tmp_path / "manifest.json"),
        "--manifest-sha256",
        "a" * 64,
        "--runtime",
        str(tmp_path),
        "--strict",
        "--json",
    ]
    options = ["--crawl-run", str(ids[1]), "--crawl-evidence-sha256", digest, "--config", str(cfg)]
    result = CliRunner().invoke(app, argv + options)
    assert result.exit_code == 5, result.output
    data = json.loads(result.stdout)
    assert data["data"]["crawl_binding"] == {
        "crawl_run_id": ids[1],
        "evidence_sha256": digest,
        "root_snapshot_sha256": sha(broker.root_html),
        "root_matches_stored_observation": True,
        "subresource_provenance_verified": False,
    }
    assert data["meta"]["request_count"] == 0 and not data["meta"]["complete"]
    assert not data["data"]["execution_authorized"] and db.read_bytes() == before
    assert browser.call_count == 1
    for opts in (
        ["--crawl-run", str(ids[1])],
        ["--config", str(cfg)],
        ["--crawl-evidence-sha256", digest],
    ):
        result = CliRunner().invoke(app, argv + opts)
        assert result.exit_code == 2
    assert browser.call_count == 1


@pytest.mark.parametrize(
    "mode", ["wrong_digest", "wrong_run", "wrong_bytes", "wrong_url", "missing_db"]
)
def test_binding_refuses_before_browser(tmp_path, monkeypatch, mode):
    db, ids, _, _ = fixture(tmp_path)
    before = db.read_bytes()
    digest = read_finding_run(db, ids[1])["evidence"]["sha256"]
    broker = make_broker(
        B if mode == "wrong_url" else A,
        b"<html><body>other</body></html>" if mode == "wrong_bytes" else None,
    )
    binding = CrawlReplayBinding(
        tmp_path / "missing.sqlite3" if mode == "missing_db" else db,
        ids[0] if mode == "wrong_run" else ids[1],
        "0" * 64 if mode == "wrong_digest" else digest,
    )
    browser = Mock()
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rb, "load_bundle", lambda *a, **k: (broker, 1))
    monkeypatch.setattr(rs, "render_replay", browser)
    with pytest.raises(SeoError):
        rs.inspect_offline_replay(
            tmp_path / "manifest.json",
            "a" * 64,
            runtime=tmp_path,
            cancellation=CrawlCancellation(),
            binding=binding,
        )
    browser.assert_not_called()
    assert db.read_bytes() == before and not (tmp_path / "missing.sqlite3").exists()


def test_binding_revalidated_after_browser(tmp_path, monkeypatch):
    db, ids, _, _ = fixture(tmp_path)
    broker = make_broker()
    binding = CrawlReplayBinding(db, ids[1], read_finding_run(db, ids[1])["evidence"]["sha256"])
    initial = binding.verify(broker)
    verify = Mock(side_effect=[initial, {**initial, "evidence_sha256": "0" * 64}])
    monkeypatch.setattr(CrawlReplayBinding, "verify", verify)
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rb, "load_bundle", lambda *a, **k: (broker, 1))
    monkeypatch.setattr(
        rs,
        "render_replay",
        Mock(return_value=rs.ReplayCapture(broker.root_html, sha(broker.root_html), rs._BROWSER)),
    )
    with pytest.raises(SeoError, match="changed during replay"):
        rs.inspect_offline_replay(
            tmp_path / "manifest.json",
            "a" * 64,
            runtime=tmp_path,
            cancellation=CrawlCancellation(),
            binding=binding,
        )
    assert verify.call_count == 2
