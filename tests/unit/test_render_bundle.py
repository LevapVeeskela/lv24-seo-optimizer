"""Frozen offline replay never reaches parent acquisition and binds every byte."""

import hashlib
import json
import os
import platform
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl import render_bundle as rb
from lv24_seo.crawl import render_supervisor as rs
from lv24_seo.crawl.cancellation import CrawlCancellation

ROOT = "https://fixture.invalid/"
RAW = b"<!doctype html><html><head><title>Shell</title></head><body></body></html>"
DOM = b"<!doctype html><html><head><title>Hydrated</title></head><body></body></html>"
JS = b"document.title='Hydrated'"
linux = pytest.mark.skipif(platform.system() != "Linux", reason="Linux-only descriptor guards")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def bundle(tmp_path):
    resources = [
        {"url": ROOT, "kind": "document", "file": "page.html", "sha256": sha(RAW)},
        {"url": ROOT + "app.js", "kind": "script", "file": "app.js", "sha256": sha(JS)},
    ]
    (tmp_path / "page.html").write_bytes(RAW)
    (tmp_path / "app.js").write_bytes(JS)
    return {"version": 1, "root": ROOT, "resources": resources}


def manifest(tmp_path, data):
    p = tmp_path / "manifest.json"
    raw = json.dumps(data).encode()
    p.write_bytes(raw)
    return p, sha(raw)


def args(path, digest):
    return [
        "report",
        "render-offline-replay",
        "--manifest",
        str(path),
        "--manifest-sha256",
        digest,
        "--runtime",
        str(path.parent),
        "--strict",
        "--json",
    ]


def test_unsupported_runtime_precedes_bundle_read(tmp_path, monkeypatch):
    load = Mock()
    monkeypatch.setattr(rb, "load_bundle", load)
    monkeypatch.setattr(rs.platform, "system", lambda: "Windows")
    p, digest = manifest(tmp_path, bundle(tmp_path))
    r = CliRunner().invoke(app, args(p, digest))
    assert r.exit_code == 2
    load.assert_not_called()


def test_cli_report_offline_even_with_mocked_loader(tmp_path, monkeypatch):
    from lv24_seo.crawl import render_acquire
    from lv24_seo.crawl.models import FetchResult
    from lv24_seo.crawl.render_broker import ReplayBroker

    broker = ReplayBroker(
        ROOT,
        [(FetchResult(ROOT, 200, ROOT, {"Content-Type": "text/html"}, RAW), "document", sha(RAW))],
    )
    p, digest = manifest(tmp_path, bundle(tmp_path))
    load = Mock(return_value=(broker, 1))
    browser = Mock(return_value=rs.ReplayCapture(DOM, sha(DOM), rs._BROWSER))
    fetch = Mock(side_effect=AssertionError("network acquisition forbidden"))
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rb, "load_bundle", load)
    monkeypatch.setattr(rs, "render_replay", browser)
    monkeypatch.setattr(render_acquire, "acquire_replay_with_receipt", fetch)
    r = CliRunner().invoke(app, args(p, digest))
    assert r.exit_code == 5, r.output
    result = json.loads(r.stdout)
    assert result["data"]["profile"] == "isolated_offline_replay_v1"
    assert result["data"]["manifest_sha256"] == digest
    assert result["meta"]["request_count"] == result["meta"]["request_budget"] == 0
    assert result["meta"]["truncated"] and not result["meta"]["complete"]
    assert result["data"]["changed_signals"] == ["title"]
    assert not result["data"]["execution_authorized"]
    assert load.call_args.kwargs["cancellation"] is browser.call_args.kwargs["cancellation"]
    fetch.assert_not_called()


@linux
def test_verified_bytes_are_pinned_in_memory(tmp_path):
    p, digest = manifest(tmp_path, bundle(tmp_path))
    broker, count = rb.load_bundle(p, digest, cancellation=CrawlCancellation())
    assert count == 2 and broker.root_html == RAW
    (tmp_path / "app.js").write_bytes(b"changed after validation")
    assert (
        broker.decide(
            method="GET",
            url=ROOT + "app.js",
            resource_type="script",
            main_frame=True,
            navigation=False,
        ).response.body
        == JS
    )


@linux
@pytest.mark.parametrize(
    "problem",
    [
        "wrong_manifest",
        "wrong_body",
        "traversal",
        "foreign",
        "duplicate_url",
        "duplicate_file",
        "bad_kind",
        "wrong_order",
        "symlink",
        "fifo",
        "directory",
        "oversize",
        "cancel",
        "duplicate_key",
        "manifest_symlink",
    ],
)
def test_invalid_bundle_fails_before_browser(tmp_path, monkeypatch, problem):
    data = bundle(tmp_path)
    rows = data["resources"]
    script = tmp_path / "app.js"
    if problem == "traversal":
        rows[1]["file"] = "../app.js"
    elif problem == "foreign":
        rows[1]["url"] = "https://other.invalid/app.js"
    elif problem == "duplicate_url":
        rows[1]["url"] = ROOT
    elif problem == "duplicate_file":
        rows.append({**rows[1], "url": ROOT + "another.js"})
    elif problem == "bad_kind":
        rows[1]["kind"] = "stylesheet"
    elif problem == "wrong_order":
        rows.reverse()
    elif problem in {"symlink", "fifo", "directory"}:
        script.unlink()
        if problem == "symlink":
            script.symlink_to(tmp_path / "page.html")
        elif problem == "fifo":
            os.mkfifo(script)
        else:
            script.mkdir()
    elif problem == "wrong_body":
        script.write_bytes(b"tampered")
    elif problem == "oversize":
        body = b"x" * (rb.MAX_RESOURCE_BYTES + 1)
        script.write_bytes(body)
        rows[1]["sha256"] = sha(body)
    p, digest = manifest(tmp_path, data)
    if problem == "wrong_manifest":
        digest = "0" * 64
    elif problem == "duplicate_key":
        raw = p.read_bytes().replace(b'"version": 1', b'"version": 1, "version": 1')
        p.write_bytes(raw)
        digest = sha(raw)
    elif problem == "manifest_symlink":
        target = tmp_path / "real.json"
        p.rename(target)
        p.symlink_to(target)
    token = CrawlCancellation()
    if problem == "cancel":
        token.cancel()
    browser = Mock()
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(rs, "render_replay", browser)
    with pytest.raises(SeoError):
        rs.inspect_offline_replay(p, digest, runtime=tmp_path, cancellation=token)
    browser.assert_not_called()
