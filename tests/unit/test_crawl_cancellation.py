"""Cooperative cancellation tests."""

import json
import signal
import threading
import time

import httpx
import pytest

from lv24_seo.core.config import CrawlConfig, ProjectConfig, SeoConfig
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.secrets import SecretStore
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.services import SeoService
from lv24_seo.store import Store

BASE = "https://example.com/"


@pytest.mark.parametrize("stage", ["before", "page", "sitemap"])
def test_cancelled_crawl_persists_only_completed_pages(tmp_path, monkeypatch, stage):
    token = CrawlCancellation()
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            if stage == "sitemap":
                token.cancel()
            return httpx.Response(404, text="missing")
        if req.url.path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text='<html><title>Home</title><a href="/next">Next</a></html>',
            )
        if req.url.path == "/next":
            token.cancel()
            return httpx.Response(200, text="<html>Not complete</html>")
        pytest.fail("request escaped")

    def resolver(_):
        assert not token.requested
        return ["93.184.215.14"]

    if stage == "before":
        token.cancel()
    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=resolver)
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **kwargs: fetcher)
    config = SeoConfig(
        project=ProjectConfig(name="Test", base_url=BASE), crawl=CrawlConfig(max_urls=10)
    )
    with Store(tmp_path / "seo.sqlite3") as store:
        service = SeoService(config, store=store, secrets=SecretStore(env={}))
        property_id = service._crawl_property_id(BASE)
        store.upsert_page(property_id, BASE + "next", status=200, index_state="indexable")
        prior = tuple(
            store.conn.execute("SELECT * FROM pages WHERE url=?", (BASE + "next",)).fetchone()
        )
        p = service.crawl_and_store(
            start_url=BASE,
            cancellation=token,
            include_observations=True,
            include_finding_observations=True,
        )
        assert p["ok"] and envelope_exit_code(p) == 5
        assert p["data"]["summary"]["cancelled"]
        assert p["data"]["summary"]["request_count"] == len(calls)
        assert p["data"]["observations"]["truncated"]
        assert not p["data"]["finding_observations"]["scope_complete"]
        expected = [BASE] if stage == "page" else []
        assert [
            r[0]
            for r in store.conn.execute("SELECT url FROM pages ORDER BY url")
            if r[0] != BASE + "next"
        ] == expected
        assert (
            tuple(
                store.conn.execute("SELECT * FROM pages WHERE url=?", (BASE + "next",)).fetchone()
            )
            == prior
        )
        row = store.conn.execute("SELECT status,stats_json FROM runs").fetchone()
        assert row[0] == "partial" and json.loads(row[1])["cancelled"]
        assert (
            calls
            == {
                "before": [],
                "sitemap": ["/robots.txt", "/sitemap.xml"],
                "page": ["/robots.txt", "/sitemap.xml", "/", "/next"],
            }[stage]
        )


@pytest.mark.parametrize("stage", ["retry", "pace"])
def test_cancellation_interrupts_long_wait(stage):
    token = CrawlCancellation()
    calls = []
    entered = threading.Event()

    def handler(req):
        calls.append(req.url.path)
        if stage == "retry":
            entered.set()
            return httpx.Response(429, headers={"Retry-After": "30"})
        return httpx.Response(200, text="ok")

    with Fetcher(transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"]) as f:
        f.set_cancellation(token)
        if stage == "pace":
            assert f.fetch(BASE).status == 200
            f.politeness_delay = 30
            entered.set()

        def cancel():
            assert entered.wait(2)
            time.sleep(0.05)
            token.cancel()

        worker = threading.Thread(target=cancel)
        worker.start()
        start = time.monotonic()
        result = f.fetch(BASE + "next")
        elapsed = time.monotonic() - start
        worker.join(timeout=2)
        assert result.error == "cancelled"
        assert len(calls) == 1
        assert elapsed < 2


def test_stream_cancel_discards_body():
    token = CrawlCancellation()

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield b"<html>"
            token.cancel()
            yield b"partial</html>"

    with Fetcher(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Body())),
        resolver=lambda _: ["93.184.215.14"],
    ) as f:
        f.set_cancellation(token)
        result = f.fetch(BASE)
        assert result.error == "cancelled" and result.body == b"" and result.status == 0
        assert f.request_count == 1


def test_cli_sigint_handler_restored(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from lv24_seo.cli.main import app

    previous = signal.getsignal(signal.SIGINT)

    def handler(req):
        signal.raise_signal(signal.SIGINT)
        return httpx.Response(200, text="User-agent: *\nDisallow:\n")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"])
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **kwargs: fetcher)
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[project]\nname = "Test"\nbase_url = "https://example.com/"\n[storage]\ndata_dir = "."\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app, ["crawl", "--start", BASE, "--config", str(cfg), "--cooperative-cancel", "--json"]
    )
    assert result.exit_code == 5, result.output
    assert json.loads(result.stdout)["data"]["summary"]["cancelled"]
    assert signal.getsignal(signal.SIGINT) == previous
