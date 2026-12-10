"""Bounded opt-in crawler workers: budget, stop, cookies and real TCP."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from lv24_seo.core.config import CrawlConfig, ProjectConfig, SeoConfig
from lv24_seo.core.errors import SeoError
from lv24_seo.core.secrets import SecretStore
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.services import SeoService

BASE = "https://example.com/"


def service(base=BASE):
    return SeoService(
        SeoConfig(
            project=ProjectConfig(name="Test", base_url=base), crawl=CrawlConfig(max_urls=20)
        ),
        secrets=SecretStore(env={}),
    )


def mock(handler, **kwargs):
    return Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        **kwargs,
    )


def test_atomic_attempt_budget_and_input_order():
    calls = []
    urls = [BASE + str(i) for i in range(8)]

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, text="ok")

    with mock(handler) as f:
        f.limit_requests(3)
        rows = f.fetch_batch(urls, workers=8)
        assert f.request_count == 3
        assert [r.url for r in rows] == urls
        assert sum(r.status == 200 for r in rows) == 3
        assert sum(r.error == "request_budget_exhausted" for r in rows) == 5
    assert len(calls) == len(set(calls)) == 3


def test_parallel_429_stops_sibling_redirect_and_retries():
    calls = []
    entered = threading.Barrier(2)

    def handler(req):
        calls.append(req.url.path)
        entered.wait(5)
        if req.url.path == "/throttle":
            return httpx.Response(429, headers={"Retry-After": "0"})
        assert req.url.path == "/redirect"
        deadline = time.monotonic() + 5
        while not f.rate_limit_deferred and time.monotonic() < deadline:
            time.sleep(0.005)
        assert f.rate_limit_deferred
        return httpx.Response(302, headers={"Location": "/never"})

    with mock(handler, sleep=lambda _: pytest.fail("unexpected retry")) as f:
        rows = f.fetch_batch([BASE + "throttle", BASE + "redirect"], workers=2)
        assert rows[0].status == 429
        assert rows[1].error == "rate_limit_deferred"
        assert f.fetch(BASE + "never").error == "rate_limit_deferred"
        assert f.request_count == 2
    assert sorted(calls) == ["/redirect", "/throttle"]


def test_batch_does_not_send_or_retain_cookies():
    def handler(req):
        path = req.url.path
        if path == "/seed":
            return httpx.Response(200, headers={"Set-Cookie": "seed=yes; Path=/"})
        if path == "/after":
            assert req.headers.get("cookie") == "seed=yes"
            return httpx.Response(200)
        assert not req.headers.get("cookie")
        return httpx.Response(200, headers={"Set-Cookie": "batch=bad; Path=/"})

    with mock(handler) as f:
        assert f.fetch(BASE + "seed").status == 200
        assert all(r.status == 200 for r in f.fetch_batch([BASE + "a", BASE + "b"], workers=2))
        assert f.fetch(BASE + "after").status == 200


def test_batch_honors_pacing_and_cancellation():
    calls = []
    pauses = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200)

    with mock(handler, sleep=pauses.append) as f:
        f.politeness_delay = 1
        rows = f.fetch_batch([BASE + "a", BASE + "b"], workers=2)
        assert all(r.status == 200 for r in rows)
        assert calls == ["/a", "/b"] and len(pauses) == 1
        token = CrawlCancellation()
        token.cancel()
        f.set_cancellation(token)
        assert all(r.error == "cancelled" for r in f.fetch_batch([BASE + "c"], workers=2))
        assert f.request_count == 2


@pytest.mark.parametrize("workers", [0, 9, True])
def test_bad_workers_refused_before_transport(monkeypatch, workers):
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: pytest.fail("transport"))
    result = service().crawl_and_store(start_url=BASE, workers=workers)
    assert not result["ok"] and result["error"]["code"] == "INVALID_INPUT"


def test_batch_limit_refused():
    with mock(lambda _: pytest.fail("transport")) as f:
        with pytest.raises(SeoError, match="batch exceeds"):
            f.fetch_batch([BASE, BASE + "a"], workers=1)
        assert f.request_count == 0


def test_service_drains_batch_after_throttle():
    calls = []
    entered = threading.Barrier(2)

    def handler(req):
        path = req.url.path
        calls.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if path == "/sitemap.xml":
            return httpx.Response(404)
        if path == "/":
            return httpx.Response(
                200,
                text='<a href="/a">A</a><a href="/b">B</a><a href="/never">C</a>',
                headers={"Content-Type": "text/html"},
            )
        entered.wait(5)
        if path == "/a":
            return httpx.Response(429, headers={"Retry-After": "0"})
        assert path == "/b"
        return httpx.Response(200, text="<html><title>B</title></html>")

    with mock(handler) as f:
        out = service()._walk_site(f, BASE, 10, workers=2)
    assert out.workers_effective == 2 and out.truncated
    assert out.deferred_reason == "rate_limit_deferred"
    assert [(p.url, p.status) for p in out.pages] == [
        (BASE, 200),
        (BASE + "a", 429),
        (BASE + "b", 200),
    ]
    assert calls[:3] == ["/robots.txt", "/sitemap.xml", "/"]
    assert sorted(calls[3:]) == ["/a", "/b"]
    assert out.request_count == 5


def test_service_crawl_delay_serial_fallback():
    calls = []
    pauses = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 1\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(
                200,
                text='<a href="/a">A</a><a href="/b">B</a>',
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(200)

    with mock(handler, sleep=pauses.append) as f:
        out = service()._walk_site(f, BASE, 10, workers=4)
    assert out.workers_requested == 4 and out.workers_effective == 1
    assert calls == ["/robots.txt", "/sitemap.xml", "/", "/a", "/b"]
    assert len(pauses) == 4
    assert any("disabled by pacing" in n for n in out.coverage_notes)


def test_real_tcp_parallel_frontier():
    entered = threading.Barrier(4)
    lock = threading.Lock()
    calls = []
    active = 0
    peak = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            nonlocal active, peak
            with lock:
                calls.append(self.path)
            status = 200
            if self.path == "/robots.txt":
                body = b"User-agent: *\nDisallow:\n"
            elif self.path == "/sitemap.xml":
                status, body = 404, b""
            elif self.path == "/":
                body = b"".join(f'<a href="/p{i}">Page</a>'.encode() for i in range(4))
            else:
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    entered.wait(8)
                    body = b"<html><title>Leaf</title></html>"
                finally:
                    with lock:
                        active -= 1
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = f"http://127.0.0.1:{server.server_port}/"
        try:
            with Fetcher(allow_private=True, timeout=10) as f:
                out = service(root)._walk_site(f, root, 5, workers=4)
        finally:
            server.shutdown()
            thread.join(5)
    assert peak == 4
    assert [p.url for p in out.pages] == [root, *[root + f"p{i}" for i in range(4)]]
    assert out.graph.nodes == 5 and out.graph.edges == 4
    assert not out.truncated and not out.errors and not out.blocked
    assert out.request_count == len(calls) == 7


def test_parallel_redirect_hops_share_budget():
    entered = threading.Barrier(2)
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path in ("/a", "/b"):
            entered.wait(5)
            return httpx.Response(302, headers={"Location": req.url.path + "/end"})
        return httpx.Response(200)

    with mock(handler) as f:
        f.limit_requests(3)
        rows = f.fetch_batch([BASE + "a", BASE + "b"], workers=2)
        assert f.request_count == 3
        assert sum(r.status == 200 for r in rows) == 1
        assert sum(r.error == "request_budget_exhausted" for r in rows) == 1
    assert len(calls) == 3


def test_parallel_cancellation_retains_completed_sibling(monkeypatch):
    token = CrawlCancellation()
    done = threading.Event()
    calls = []

    def handler(req):
        path = req.url.path
        calls.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if path == "/sitemap.xml":
            return httpx.Response(404)
        if path == "/":
            return httpx.Response(
                200,
                text='<a href="/a">A</a><a href="/b">B</a><a href="/c">C</a>',
                headers={"Content-Type": "text/html"},
            )
        if path == "/b":
            assert done.wait(5)
            token.cancel()
        else:
            assert path == "/a"
        return httpx.Response(200, text="<html><title>Page</title></html>")

    with mock(handler) as f:
        original = f.fetch

        def fetch(url, *, allow_url=None, max_bytes=None):
            result = original(url, allow_url=allow_url, max_bytes=max_bytes)
            if url == BASE + "a":
                done.set()
            return result

        monkeypatch.setattr(f, "fetch", fetch)
        out = service()._walk_site(f, BASE, 10, workers=2, cancellation=token)
    assert out.cancelled and out.truncated
    assert [p.url for p in out.pages] == [BASE, BASE + "a"]
    assert sorted(calls[3:]) == ["/a", "/b"]
    assert out.request_count == 5


def test_cli_worker_provenance_and_persistence(tmp_path, monkeypatch):
    import json

    from typer.testing import CliRunner

    from lv24_seo.cli.main import app
    from lv24_seo.store import Store

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text="<html><title>Page</title></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    hashes = []
    for workers, adaptive in ((1, False), (4, False), (4, True)):
        path = tmp_path / f"{workers}-{adaptive}"
        path.mkdir()
        cfg = path / "seo.toml"
        cfg.write_text(
            '[project]\nname="Test"\nbase_url="https://example.com/"\n[storage]\ndata_dir="."\n',
            encoding="utf-8",
        )
        monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: mock(handler))
        result = CliRunner().invoke(
            app,
            [
                "crawl",
                "--config",
                str(cfg),
                "--workers",
                str(workers),
                *(["--adaptive-workers"] if adaptive else []),
                "--finding-observations",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["ok"]
        hashes.append(payload["data"]["finding_observations"]["crawl_settings_sha256"])
        with Store(path / "seo.sqlite3") as store:
            row = store.conn.execute("SELECT status,stats_json FROM runs").fetchone()
            assert row[0] == "ok"
            stats = json.loads(row[1])
            assert stats.get("workers_effective", 1) == workers
            if adaptive:
                assert stats["adaptive_workers"] == payload["meta"]["adaptive_workers"]
                assert stats["adaptive_workers"]["profile"] == "batch_aimd_v1"
        assert payload["meta"].get("workers_effective", 1) == workers
    assert len(set(hashes)) == 3


def test_adaptive_controller_increase_decrease_and_hold():
    from lv24_seo.crawl.adaptive import BatchController
    from lv24_seo.crawl.models import FetchResult

    c = BatchController(4)

    def batch(n, status=200, ms=10, error=None):
        c.observe([FetchResult(BASE, status, BASE, elapsed_ms=ms, error=error) for _ in range(n)])

    batch(1)
    assert c.current == 1
    batch(1)
    assert c.current == 2
    batch(2)
    batch(2)
    assert c.current == 3
    batch(3)
    batch(3)
    assert c.current == 4
    batch(4, status=503)
    assert c.current == 2
    batch(2, ms=1500)
    assert c.current == 1
    batch(1, status=404)
    assert c.current == 1 and c.healthy == 0
    assert c.summary()["peak_submitted"] == 4
    assert c.increases == 3 and c.decreases == 2


def test_adaptive_service_bounds_and_throttle():
    calls = []
    sizes = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(
                200,
                text="".join(f'<a href="/p{i}">P</a>' for i in range(20)),
                headers={"Content-Type": "text/html"},
            )
        if req.url.path == "/p5":
            return httpx.Response(503)
        if req.url.path == "/p9":
            return httpx.Response(429)
        assert not req.headers.get("cookie")
        return httpx.Response(200, text="<html><title>Page</title></html>")

    with mock(handler) as f:
        original = f.fetch_batch

        def record(urls, **kw):
            sizes.append(len(urls))
            results = original(urls, **kw)
            for result in results:
                result.elapsed_ms = 10
            return results

        f.fetch_batch = record
        out = service()._walk_site(f, BASE, 21, workers=4, adaptive=True)
    assert sizes[:5] == [1, 1, 2, 2, 3]
    assert out.adaptive_stats["peak_submitted"] == 3
    assert out.adaptive_stats["decreases"] >= 1
    assert out.deferred_reason == "rate_limit_deferred" and out.truncated
    assert calls.count("/p9") == 1
    assert "/p19" not in calls
    assert len(calls) == out.request_count


def test_adaptive_pacing_and_invalid_workers(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 1\n")
        return httpx.Response(404)

    with mock(handler, sleep=lambda _: None) as f:
        out = service()._walk_site(f, BASE, 10, workers=4, adaptive=True)
    assert out.adaptive_requested and out.adaptive_stats is None
    assert out.workers_effective == 1
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: pytest.fail("transport"))
    result = service().crawl_and_store(start_url=BASE, workers=1, adaptive=True)
    assert not result["ok"] and result["error"]["code"] == "INVALID_INPUT"
