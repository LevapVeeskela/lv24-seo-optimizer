"""Use actual Fetcher with synthetic transport; no live network or browser."""

import httpx
import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.crawl import render_acquire as ra
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.crawl.render_ipc import ReplaySession

ROOT = "https://example.com/"
SCRIPT = ROOT + "hydrate.js"
ITEMS = [(ROOT, "document"), (SCRIPT, "script")]


def install(monkeypatch, *, robots=None, script=None, address="93.184.216.34"):
    requests = []

    def handler(req):
        requests.append(req)
        if req.url.path == "/robots.txt":
            return robots if robots is not None else httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(
                200,
                content=b"<html>fixture</html>",
                headers={"Content-Type": "text/html", "Set-Cookie": "synthetic=secret"},
            )
        return (
            script
            if script is not None
            else httpx.Response(
                200,
                content=b"document.title='fixture'",
                headers={"Content-Type": "application/javascript"},
            )
        )

    def factory(**kwargs):
        assert kwargs["allow_private"] is False
        assert kwargs["stateless"] is True
        assert kwargs["max_redirects"] == 0
        return Fetcher(
            transport=httpx.MockTransport(handler),
            resolver=lambda _: [address],
            **kwargs,
        )

    monkeypatch.setattr(ra, "Fetcher", factory)
    return requests


def test_acquisition_and_no_cookie_forwarding(monkeypatch):
    requests = install(monkeypatch)
    broker = ra.acquire_replay(ROOT, ITEMS)
    assert [r.url.path for r in requests] == ["/robots.txt", "/", "/hydrate.js"]
    assert all(not r.headers.get("cookie") for r in requests)
    assert ReplaySession(broker).incomplete
    response = broker.decide(
        method="GET", url=SCRIPT, resource_type="script", main_frame=True, navigation=False
    ).response
    assert response is not None
    assert response.body == b"document.title='fixture'"
    assert "Set-Cookie" not in response.headers()


@pytest.mark.parametrize(
    "robots",
    [
        httpx.Response(200, content=b"User-agent: *\nDisallow: /hydrate.js"),
        httpx.Response(503),
        httpx.Response(403),
        httpx.Response(302, headers={"Location": "http://127.0.0.1/robots.txt"}),
        httpx.Response(200, content=b"\xff"),
    ],
)
def test_robots_failure_stops_before_page_fetch(monkeypatch, robots):
    requests = install(monkeypatch, robots=robots)
    with pytest.raises(SeoError):
        ra.acquire_replay(ROOT, ITEMS)
    assert [r.url.path for r in requests] == ["/robots.txt"]


@pytest.mark.parametrize(
    "script",
    [
        httpx.Response(200, content=b"not JS", headers={"Content-Type": "text/plain"}),
        httpx.Response(302, headers={"Location": "https://example.com/other.js"}),
        httpx.Response(200, content=b"x" * 500001, headers={"Content-Type": "text/javascript"}),
    ],
)
def test_resource_failure_no_follow_on_fetch(monkeypatch, script):
    requests = install(monkeypatch, script=script)
    with pytest.raises(SeoError):
        ra.acquire_replay(ROOT, [*ITEMS, (ROOT + "later.js", "script")])
    assert [r.url.path for r in requests] == ["/robots.txt", "/", "/hydrate.js"]


@pytest.mark.parametrize(
    "items",
    [
        [],
        [(SCRIPT, "script")],
        [*ITEMS, (SCRIPT, "script")],
        [*ITEMS, ("https://other.invalid/script", "script")],
        [*ITEMS, (ROOT + "image.png", "image")],
    ],
)
def test_preflight_invalid_allowlist_never_fetches(monkeypatch, items):
    requests = install(monkeypatch)
    with pytest.raises(SeoError):
        ra.acquire_replay(ROOT, items)
    assert not requests


def test_private_dns_refused_before_transport(monkeypatch):
    requests = install(monkeypatch, address="127.0.0.1")
    with pytest.raises(SeoError):
        ra.acquire_replay(ROOT, ITEMS)
    assert not requests
