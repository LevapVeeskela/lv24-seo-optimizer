"""Explicit CLI replay has no default network path and never claims completeness."""

import hashlib
import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.crawl import render_supervisor as rs

ROOT = "https://example.com/"
RAW = b"<!doctype html><html><head><title>Shell</title></head><body><main></main></body></html>"
DOM = (
    b"<!doctype html><html><head><title>Hydrated</title></head>"
    b"<body><main><h1>Fixture</h1></main></body></html>"
)


def args(tmp_path):
    return ["report", "render-replay", "--url", ROOT, "--runtime", str(tmp_path), "--json"]


def test_network_requires_explicit_opt_in(tmp_path, monkeypatch):
    call = Mock()
    monkeypatch.setattr(rs, "inspect_replay", call, raising=False)
    result = CliRunner().invoke(app, args(tmp_path))
    assert result.exit_code == 2
    assert "explicit" in json.loads(result.stdout)["error"]["message"]
    call.assert_not_called()


def test_cli_success_is_always_partial(tmp_path, monkeypatch):
    from lv24_seo.crawl import render_acquire
    from lv24_seo.crawl.models import FetchResult
    from lv24_seo.crawl.render_broker import ReplayBroker

    broker = ReplayBroker(
        ROOT,
        [
            (
                FetchResult(ROOT, 200, ROOT, {"Content-Type": "text/html"}, RAW),
                "document",
                hashlib.sha256(RAW).hexdigest(),
            )
        ],
    )
    fetch = Mock(return_value=(broker, 2))
    render = Mock(return_value=rs.ReplayCapture(DOM, hashlib.sha256(DOM).hexdigest(), rs._BROWSER))
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(render_acquire, "acquire_replay_with_receipt", fetch, raising=False)
    monkeypatch.setattr(rs, "render_replay", render)
    result = CliRunner().invoke(app, [*args(tmp_path), "--allow-network", "--strict"])
    assert result.exit_code == 5, result.output
    p = json.loads(result.stdout)
    assert p["ok"] and p["meta"]["truncated"] and not p["meta"]["complete"]
    assert p["meta"]["request_count"] == 2
    assert p["data"]["profile"] == "isolated_render_replay_v1"
    assert p["data"]["raw"]["sha256"] == hashlib.sha256(RAW).hexdigest()
    assert p["data"]["rendered"]["sha256"] == hashlib.sha256(DOM).hexdigest()
    assert {"title", "h1"} <= set(p["data"]["changed_signals"])
    assert not p["data"]["indexability_verified"] and not p["data"]["execution_authorized"]
    assert "Hydrated" not in result.stdout and "Fixture" not in result.stdout
    assert fetch.call_count == render.call_count == 1
    assert fetch.call_args.kwargs["cancellation"] is render.call_args.kwargs["cancellation"]
    assert not list(tmp_path.iterdir())


def test_unsupported_platform_before_network(tmp_path, monkeypatch):
    from lv24_seo.crawl import render_acquire

    fetch = Mock()
    monkeypatch.setattr(render_acquire, "acquire_replay_with_receipt", fetch, raising=False)
    monkeypatch.setattr(rs.platform, "system", lambda: "Windows")
    result = CliRunner().invoke(app, [*args(tmp_path), "--allow-network"])
    assert result.exit_code == 2
    assert "requires Linux" in json.loads(result.stdout)["error"]["message"]
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "flag,url", [("--script", "https://other.invalid/x"), ("--stylesheet", ROOT)]
)
def test_invalid_allowlist_before_transport(tmp_path, monkeypatch, flag, url):
    from lv24_seo.crawl import render_acquire

    transport = Mock()
    monkeypatch.setattr(rs, "_validated_runtime", lambda p: p)
    monkeypatch.setattr(render_acquire, "Fetcher", transport)
    result = CliRunner().invoke(app, [*args(tmp_path), "--allow-network", flag, url])
    assert result.exit_code == 2
    transport.assert_not_called()
