"""Opt-in real crawl acquisition and root-bound isolated replay."""

import hashlib

import httpx
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.config import load_config
from lv24_seo.crawl import render_acquire, render_capture, render_supervisor
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.crawl.render_supervisor import ReplayCapture
from lv24_seo.services import SeoService
from lv24_seo.store import Store

ROOT = "https://example.com/"
BODY = b"<html><title>raw</title><script src='/hydrate.js'></script><h1>raw</h1></html>"
RENDERED = b"<html><title>rendered</title><h1>rendered</h1></html>"


def setup(tmp_path, monkeypatch, *, root=BODY, blocked=False):
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[storage]\ndata_dir="."\n[project]\nbase_url="https://example.com/"\n', encoding="utf-8"
    )
    calls = []

    def factory(parent, **kwargs):
        def handler(req):
            calls.append((parent, req.url.path))
            if req.url.path == "/robots.txt":
                return httpx.Response(
                    200,
                    text="User-agent: *\nDisallow: /hydrate.js\n"
                    if parent == "replay" and blocked
                    else "User-agent: *\nDisallow:\n",
                )
            if req.url.path == "/sitemap.xml":
                return httpx.Response(404, text="missing")
            if req.url.path == "/":
                assert parent == "crawl"
                return httpx.Response(200, content=root, headers={"Content-Type": "text/html"})
            assert req.url.path == "/hydrate.js" and parent == "replay"
            assert not req.headers.get("cookie")
            return httpx.Response(
                200,
                content=b"document.title='rendered'",
                headers={"Content-Type": "application/javascript"},
            )

        return Fetcher(
            transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"], **kwargs
        )

    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **kw: factory("crawl", **kw))
    monkeypatch.setattr(render_acquire, "Fetcher", lambda **kw: factory("replay", **kw))
    monkeypatch.setattr(render_capture, "_validated_runtime", lambda p: p)

    def render(broker, **kwargs):
        assert broker.root_html == BODY
        assert (
            broker.decide(
                method="GET",
                url=ROOT + "hydrate.js",
                resource_type="script",
                main_frame=True,
                navigation=False,
            ).response
            is not None
        )
        return ReplayCapture(RENDERED, hashlib.sha256(RENDERED).hexdigest(), "synthetic")

    monkeypatch.setattr(render_supervisor, "render_replay", render)
    return cfg, calls


def test_actual_crawl_reuses_root_and_preserves_raw_run(tmp_path, monkeypatch):
    cfg, calls = setup(tmp_path, monkeypatch)
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        service = SeoService(load_config(cfg), store=store)
        result = service.crawl_and_store(
            start_url=ROOT,
            max_urls=5,
            render_plan=render_capture.CrawlReplayPlan(tmp_path, (ROOT + "hydrate.js",)),
        )
        assert result["ok"], result
        assert result["meta"]["truncated"]
        replay = result["data"]["render_replay"]
        assert replay["ok"], replay
        assert replay["meta"]["request_count"] == replay["meta"]["request_budget"] == 2
        receipt = replay["data"]["crawl_binding"]
        assert receipt["root_reused_from_crawl"] and receipt["root_matches_stored_observation"]
        assert receipt["root_snapshot_sha256"] == hashlib.sha256(BODY).hexdigest()
        assert not receipt["subresource_provenance_verified"]
        assert result["data"]["summary"]["request_count"] == 3
        assert receipt["crawl_run_id"] == result["meta"]["finding_run_id"]
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert calls == [
            ("crawl", "/robots.txt"),
            ("crawl", "/sitemap.xml"),
            ("crawl", "/"),
            ("replay", "/robots.txt"),
            ("replay", "/hydrate.js"),
        ]


def test_robots_refusal_retains_raw_run_and_never_fetches_resource(tmp_path, monkeypatch):
    cfg, calls = setup(tmp_path, monkeypatch, blocked=True)
    with Store(tmp_path / "seo.sqlite3") as store:
        result = SeoService(load_config(cfg), store=store).crawl_and_store(
            start_url=ROOT,
            max_urls=5,
            render_plan=render_capture.CrawlReplayPlan(tmp_path, (ROOT + "hydrate.js",)),
        )
        assert result["ok"] and result["meta"]["truncated"]
        assert not result["data"]["render_replay"]["ok"]
        assert calls[-1] == ("replay", "/robots.txt") and len(calls) == 4
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


def test_invalid_plan_fails_before_crawl_acquisition(tmp_path, monkeypatch):
    cfg, calls = setup(tmp_path, monkeypatch)
    with Store(tmp_path / "seo.sqlite3") as store:
        service = SeoService(load_config(cfg), store=store)
        result = service.crawl_and_store(
            start_url=ROOT,
            max_urls=5,
            render_plan=render_capture.CrawlReplayPlan(tmp_path, ("https://other.example/x.js",)),
        )
        assert not result["ok"] and not calls
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    result = CliRunner().invoke(
        app,
        [
            "crawl",
            "--start",
            ROOT,
            "--render-runtime",
            str(tmp_path),
            "--config",
            str(cfg),
            "--json",
        ],
    )
    assert result.exit_code == 2 and not calls


def test_cli_snapshot_replay_is_strict_partial(tmp_path, monkeypatch):
    import json

    cfg, calls = setup(tmp_path, monkeypatch)
    result = CliRunner().invoke(
        app,
        [
            "crawl",
            "--start",
            ROOT,
            "--max-urls",
            "5",
            "--render-runtime",
            str(tmp_path),
            "--render-script",
            ROOT + "hydrate.js",
            "--render-allow-network",
            "--strict",
            "--config",
            str(cfg),
            "--json",
        ],
    )
    assert result.exit_code == 5, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] and payload["data"]["render_replay"]["ok"]
    assert payload["data"]["render_replay"]["data"]["crawl_binding"]["root_reused_from_crawl"]
    assert len(calls) == 5


def test_unqualified_root_never_starts_post_crawl_network(tmp_path, monkeypatch):
    cfg, calls = setup(tmp_path, monkeypatch, root=b"x" * 500001)
    with Store(tmp_path / "seo.sqlite3") as store:
        result = SeoService(load_config(cfg), store=store).crawl_and_store(
            start_url=ROOT,
            max_urls=5,
            render_plan=render_capture.CrawlReplayPlan(tmp_path, (ROOT + "hydrate.js",)),
        )
        assert result["ok"] and not result["data"]["render_replay"]["ok"]
        assert all(parent == "crawl" for parent, _ in calls)
        assert store.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
