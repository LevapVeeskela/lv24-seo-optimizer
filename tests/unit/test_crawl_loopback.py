"""Real HTTP transport regression; only a disposable loopback HTTP server."""

from __future__ import annotations

import gzip
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lv24_seo.core.config import CrawlConfig, ProjectConfig, SeoConfig
from lv24_seo.core.secrets import SecretStore
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.services import SeoService
from lv24_seo.store import Store


@pytest.fixture
def local_server():
    requests = []
    entered = threading.Event()
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            requests.append(self.path)
            body = b"ok"
            headers = {}
            status = 200
            if self.path == "/robots.txt":
                body = b"User-agent: *\nDisallow:\n"
            elif self.path == "/sitemap.xml":
                status, body = 404, b"missing"
            elif self.path == "/":
                body = b'<html><title>Home</title><a href="/leaf">Leaf</a></html>'
                headers["Content-Type"] = "text/html"
            elif self.path == "/leaf":
                body = b"<html><title>Leaf</title></html>"
                headers["Content-Type"] = "text/html"
            elif self.path == "/redirect":
                status, headers = 302, {"Location": "/ok"}
            elif self.path == "/missing":
                status = 302
            elif self.path == "/unchanged":
                status, body = 304, b""
            elif self.path == "/gzip":
                body = gzip.compress(b"x" * 100_000)
                headers["Content-Encoding"] = "gzip"
            elif self.path == "/bad-gzip":
                body = gzip.compress(b"ok")[:-4]
                headers["Content-Encoding"] = "gzip"
            elif self.path == "/stall":
                body = b"partial body"
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.path == "/stall":
                self.wfile.write(body[:1])
                self.wfile.flush()
                entered.set()
                release.wait(5)
                return
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests, entered, release
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


def test_real_transport_private_opt_in_and_redirects(local_server):
    base, requests, _, _ = local_server
    with Fetcher(timeout=2) as fetcher:
        assert fetcher.fetch(base + "/ok").error == "blocked_private"
        assert not requests
    with Fetcher(timeout=2, allow_private=True) as fetcher:
        result = fetcher.fetch(base + "/redirect")
        assert result.status == 200 and result.body == b"ok"
        assert result.redirect_chain == [base + "/redirect", base + "/ok"]
        assert fetcher.fetch(base + "/missing").error == "invalid_url"
        result = fetcher.fetch(base + "/unchanged")
        assert result.status == 304 and result.body == b"" and result.error is None
        assert fetcher.request_count == 4
    assert requests == ["/redirect", "/ok", "/missing", "/unchanged"]


def test_real_transport_compressed_body_limits(local_server):
    base, requests, _, _ = local_server
    with Fetcher(timeout=2, allow_private=True, max_bytes=1024) as fetcher:
        result = fetcher.fetch(base + "/gzip")
        assert result.error == "too_large" and result.body == b""
        result = fetcher.fetch(base + "/bad-gzip")
        assert result.error == "invalid_encoding" and result.body == b""
        assert fetcher.fetch(base + "/ok").body == b"ok"
    assert requests == ["/gzip", "/bad-gzip", "/ok"]


@pytest.mark.parametrize("cancel", [False, True])
def test_real_transport_stalled_read(local_server, cancel):
    base, requests, entered, release = local_server
    token = CrawlCancellation()
    done = threading.Event()

    def stop():
        if entered.wait(3):
            token.cancel()
            done.set()

    worker = threading.Thread(target=stop, daemon=True)
    with Fetcher(timeout=1, allow_private=True) as fetcher:
        fetcher.set_cancellation(token)
        if cancel:
            worker.start()
        try:
            result = fetcher.fetch(base + "/stall")
        finally:
            release.set()
            if cancel:
                worker.join(3)
        assert not cancel or done.is_set()
        assert result.error == ("cancelled" if cancel else "timeout")
        assert result.status == 0 and result.body == b""
        assert fetcher.request_count == 1
    assert requests == ["/stall"]


def test_real_crawl_graph_preserves_nondefault_port(local_server, tmp_path, monkeypatch):
    base, requests, _, _ = local_server
    root = base + "/"
    config = SeoConfig(
        project=ProjectConfig(name="Local graph", base_url=root),
        crawl=CrawlConfig(max_urls=10),
    )
    fetcher = Fetcher(allow_private=True, timeout=2)
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **kwargs: fetcher)
    with Store(tmp_path / "seo.sqlite3") as store:
        service = SeoService(config, store=store, secrets=SecretStore(env={}))
        result = service.crawl_and_store(start_url=root)
        assert result["ok"]
        graph = result["data"]["graph"]
        assert graph["nodes"] == 2 and graph["edges"] == 1
        assert graph["orphans"] == []
        assert store.conn.execute("SELECT count(*) FROM pages").fetchone()[0] == 2
        assert store.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert requests == ["/robots.txt", "/sitemap.xml", "/", "/leaf"]
