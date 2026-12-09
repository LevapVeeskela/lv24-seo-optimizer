"""Service redirect scope: forbidden targets are never requested.

``Fetcher.fetch`` accepts ``allow_url`` and checks it before the seed request
and before every redirect hop (returning ``robots_blocked`` without issuing the
forbidden request). ``SeoService._walk_site`` wires that callback so that:

* robots rules from the seed origin never apply to another origin;
* a redirect to another origin is conservatively blocked before the request;
* the scope limit is reported in coverage notes;
* ``robots_blocked`` stays a scope fact, never a network error or a confirmed
  broken link.

These tests assert the absence of the forbidden request, not just the final
status.
"""

from __future__ import annotations

import httpx
import pytest

from lv24_seo.core.config import (
    CrawlConfig,
    ProjectConfig,
    ProvidersConfig,
    SeoConfig,
    StorageConfig,
)
from lv24_seo.core.secrets import SecretStore
from lv24_seo.crawl.fetcher import Fetcher
from lv24_seo.services import SeoService

BASE = "https://example.com/"


def _config() -> SeoConfig:
    return SeoConfig(
        project=ProjectConfig(
            name="Example", base_url=BASE, default_property="sc-domain:example.com"
        ),
        providers=ProvidersConfig(),
        crawl=CrawlConfig(max_urls=10),
        storage=StorageConfig(data_dir="data"),
    )


def _service() -> SeoService:
    return SeoService(_config(), secrets=SecretStore(env={}))


def test_off_origin_redirect_is_blocked_before_request() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host == "example.com" and request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if request.url.host == "example.com" and request.url.path == "/sitemap.xml":
            return httpx.Response(404, text="no sitemap")
        if request.url.host == "example.com" and request.url.path == "/":
            return httpx.Response(302, headers={"location": "https://evil.com/steal"})
        raise AssertionError(f"forbidden request escaped: {request.url}")

    def resolver(host: str) -> list[str]:
        return {
            "example.com": ["93.184.215.14"],
            "evil.com": ["93.184.215.99"],
        }[host]

    service = _service()
    fetcher = Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=resolver,
    )
    try:
        outcome = service._walk_site(fetcher, BASE, 10)
    finally:
        fetcher.close()

    assert "https://example.com/" in requested
    assert all("evil.com" not in url for url in requested)
    assert BASE in outcome.blocked or any(page.error == "robots_blocked" for page in outcome.pages)
    assert outcome.errors == [] or all("robots_blocked" not in item for item in outcome.errors)
    assert any("off-origin" in note for note in outcome.coverage_notes)


def test_same_origin_disallowed_redirect_is_blocked_before_request() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(404, text="no sitemap")
        if request.url.path == "/":
            return httpx.Response(302, headers={"location": "https://example.com/private"})
        raise AssertionError(f"disallowed hop was requested: {request.url}")

    def fake_robots(base_url: str):  # type: ignore[no-untyped-def]
        from lv24_seo.crawl.fetcher import RobotsPolicy

        assert base_url == "https://example.com"
        return RobotsPolicy(disallow=["/private"], allow=[], sitemaps=[])

    service = _service()
    fetcher = Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _host: ["93.184.215.14"],
    )
    fetcher.fetch_robots = fake_robots  # type: ignore[method-assign]
    try:
        outcome = service._walk_site(fetcher, BASE, 10)
    finally:
        fetcher.close()

    assert "/" in requested
    assert "/private" not in requested
    assert any(page.error == "robots_blocked" for page in outcome.pages)
    assert all("robots_blocked" not in item for item in outcome.errors)


def _resolver(host: str) -> list[str]:
    return {"example.com": ["93.184.215.14"], "evil.com": ["93.184.215.99"]}[host]


def test_second_hop_off_origin_is_not_requested() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if request.url.path == "/sitemap.xml":
            return httpx.Response(404)
        if request.url.path == "/":
            return httpx.Response(301, headers={"location": "/hop"})
        if request.url.path == "/hop":
            return httpx.Response(302, headers={"location": "https://evil.com/x"})
        raise AssertionError(f"forbidden request escaped: {request.url}")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver)
    try:
        outcome = _service()._walk_site(fetcher, BASE, 10)
    finally:
        fetcher.close()

    assert "https://example.com/hop" in requested
    assert all("evil.com" not in url for url in requested)
    assert any(page.error == "robots_blocked" for page in outcome.pages)
    assert all("robots_blocked" not in item for item in outcome.errors)


def test_seed_disallowed_by_robots_issues_no_page_request() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        raise AssertionError(f"disallowed request escaped: {request.url}")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver)
    try:
        outcome = _service()._walk_site(fetcher, BASE, 10)
    finally:
        fetcher.close()

    # Sitemaps are inventory, not pages: robots.txt disallow does not gate them,
    # but the disallowed seed itself must never be requested.
    assert "/" not in requested
    assert BASE in outcome.blocked


def test_sitemap_discovery_never_requests_another_origin() -> None:
    requested: list[str] = []
    index = (
        '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<sitemap><loc>https://evil.com/child.xml</loc></sitemap>"
        "<sitemap><loc>https://example.com/redirecting.xml</loc></sitemap>"
        "<sitemap><loc>https://example.com/ok.xml</loc></sitemap>"
        "</sitemapindex>"
    )
    urlset = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://example.com/a</loc></url>"
        "<url><loc>https://evil.com/b</loc></url>"
        "<url><loc>http://example.com/c</loc></url>"
        "</urlset>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host != "example.com" or request.url.scheme != "https":
            raise AssertionError(f"off-origin request escaped: {request.url}")
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow:\nSitemap: https://evil.com/sitemap.xml\n",
            )
        if path == "/sitemap.xml":
            return httpx.Response(200, text=index)
        if path == "/redirecting.xml":
            return httpx.Response(302, headers={"location": "https://evil.com/moved.xml"})
        if path == "/ok.xml":
            return httpx.Response(200, text=urlset)
        if path in ("/", "/a"):
            return httpx.Response(200, text="<html><body>ok</body></html>")
        raise AssertionError(f"unexpected request: {request.url}")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver)
    try:
        outcome = _service()._walk_site(fetcher, BASE, 10)
    finally:
        fetcher.close()

    assert all("evil.com" not in url for url in requested)
    assert all(url.startswith("https://example.com/") for url in requested)
    assert "https://example.com/a" in outcome.sitemap_urls
    assert "https://evil.com/b" not in outcome.sitemap_urls
    assert any("off-origin sitemap skipped" in note for note in outcome.coverage_notes)
    assert outcome.sitemap_errors == []


def test_sitemap_inventory_aggregate_cap_preserves_first_seen_order() -> None:
    requested: list[str] = []
    inventories = {"/one.xml": ["a", "b", "c"], "/two.xml": ["b", "d", "e", "f"]}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            return httpx.Response(
                200,
                text=(
                    "User-agent: *\nDisallow:\n"
                    "Sitemap: https://example.com/one.xml\n"
                    "Sitemap: https://example.com/two.xml\n"
                ),
            )
        if path in inventories:
            entries = "".join(
                f"<url><loc>https://example.com/{slug}</loc></url>" for slug in inventories[path]
            )
            return httpx.Response(200, text=f"<urlset>{entries}</urlset>")
        if path == "/sitemap.xml":
            raise AssertionError("inventory already reached its global cap")
        return httpx.Response(200, text="<html><title>Page</title></html>")

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"]
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 5)
    assert outcome.sitemap_urls == [BASE + slug for slug in ("a", "b", "c", "d", "e")]
    assert outcome.sitemap_truncated
    assert len(outcome.pages) == 5
    assert "/f" not in requested


def test_sitemap_document_cap_shared_across_top_level_candidates() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            lines = "".join(f"Sitemap: https://example.com/s{i}.xml\n" for i in range(25))
            return httpx.Response(200, text="User-agent: *\nDisallow:\n" + lines)
        if path.endswith(".xml"):
            return httpx.Response(404, text="not found")
        return httpx.Response(200, text="<html><title>Home</title></html>")

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"]
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 100)
    assert [p for p in requested if p.endswith(".xml")] == [f"/s{i}.xml" for i in range(20)]
    assert outcome.sitemap_truncated
    assert len(outcome.pages) == 1


def test_sitemap_nested_documents_consume_shared_budget() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow:\n"
                "Sitemap: https://example.com/index.xml\n"
                "Sitemap: https://example.com/index.xml\n"
                "Sitemap: https://example.com/next.xml\n",
            )
        if path == "/index.xml":
            entries = "".join(
                f"<sitemap><loc>https://example.com/child{i}.xml</loc></sitemap>" for i in range(18)
            )
            return httpx.Response(200, text=f"<sitemapindex>{entries}</sitemapindex>")
        if path.endswith(".xml"):
            return httpx.Response(404, text="not found")
        return httpx.Response(200, text="<html><title>Home</title></html>")

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"]
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 100)
    assert [p for p in requested if p.endswith(".xml")] == [
        "/index.xml",
        *[f"/child{i}.xml" for i in range(18)],
        "/next.xml",
    ]
    assert outcome.sitemap_truncated
    assert len(outcome.pages) == 1


@pytest.mark.parametrize("final_response", ["redirect", "retry", "success"])
def test_crawl_http_budget_is_enforced_inside_fetch(final_response: str) -> None:
    requested: list[str] = []
    pauses: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if path == "/sitemap.xml":
            return httpx.Response(404, text="not found")
        if path == "/":
            return httpx.Response(302, headers={"Location": "/r1"})
        if path in {"/r1", "/r2", "/r3"}:
            return httpx.Response(302, headers={"Location": f"/r{int(path[2:]) + 1}"})
        if path == "/r4":
            if final_response == "redirect":
                return httpx.Response(302, headers={"Location": "/r5"})
            if final_response == "retry":
                return httpx.Response(429, headers={"Retry-After": "30"})
            return httpx.Response(200, text="<html><title>Home</title></html>")
        if path == "/r5":
            return httpx.Response(200, text="<html><title>Late</title></html>")
        raise AssertionError(path)

    with Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        sleep=pauses.append,
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 1)
    assert requested == ["/robots.txt", "/sitemap.xml", "/", "/r1", "/r2", "/r3", "/r4"]
    assert outcome.request_count == outcome.request_budget == 7
    assert not pauses
    assert len(outcome.pages) == 1
    if final_response == "success":
        assert not outcome.truncated
        assert outcome.pages[0].status == 200 and not outcome.errors
    else:
        assert outcome.truncated
        assert outcome.pages[0].error == "request_budget_exhausted"
        assert any("request_budget_exhausted" in e for e in outcome.errors)


def test_crawl_http_budget_includes_sitemap_discovery() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            lines = "".join(f"Sitemap: https://example.com/s{i}.xml\n" for i in range(25))
            return httpx.Response(200, text="User-agent: *\nDisallow:\n" + lines)
        if path.endswith(".xml"):
            return httpx.Response(404, text="not found")
        raise AssertionError("no page budget remains")

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=lambda _: ["93.184.215.14"]
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 1)
    assert requested == ["/robots.txt", *[f"/s{i}.xml" for i in range(6)]]
    assert outcome.request_count == outcome.request_budget == 7
    assert outcome.sitemap_truncated and outcome.truncated
    assert not outcome.pages


def test_robots_redirect_retry_consumes_global_http_budget() -> None:
    requested: list[str] = []
    pauses: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requested.append(path)
        if path == "/robots.txt":
            if len(requested) == 1:
                return httpx.Response(429, headers={"Retry-After": "1"})
            return httpx.Response(302, headers={"Location": "/robots1"})
        if path in {"/robots1", "/robots2", "/robots3", "/robots4"}:
            return httpx.Response(302, headers={"Location": f"/robots{int(path[7:]) + 1}"})
        if path == "/robots5":
            return httpx.Response(503, text="unavailable")
        raise AssertionError("no budget remains")

    with Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        sleep=pauses.append,
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 1)
    assert requested == ["/robots.txt", "/robots.txt", *[f"/robots{i}" for i in range(1, 6)]]
    assert outcome.request_count == outcome.request_budget == 7
    assert outcome.truncated and outcome.robots.deferred and not outcome.pages
    assert pauses == [1.0]


def test_seed_with_userinfo_rejected_before_fetcher_creation(monkeypatch) -> None:
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: pytest.fail("unexpected fetcher"))
    p = _service().crawl_and_store(start_url="https://sample:placeholder@example.com/")
    assert not p["ok"] and p["error"]["code"] == "INVALID_INPUT"
    assert "placeholder" not in str(p)


@pytest.mark.parametrize("stage", ["robots_delay", "sitemap", "page"])
def test_crawl_defers_instead_of_waiting_or_retrying_early(stage):
    requests = []
    sleeps = []

    def handler(req):
        path = req.url.path
        requests.append(path)
        if path == "/robots.txt":
            delay = "Crawl-delay: 999999999\n" if stage == "robots_delay" else ""
            return httpx.Response(200, text="User-agent: *\nDisallow:\n" + delay)
        if path == "/sitemap.xml":
            if stage == "sitemap":
                return httpx.Response(429, headers={"Retry-After": "120"})
            return httpx.Response(404, text="missing")
        if path == "/":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text='<a href="/one">One</a><a href="/two">Two</a>',
            )
        if path == "/one":
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(200, text="unexpected")

    with Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        sleep=sleeps.append,
    ) as fetcher:
        outcome = _service()._walk_site(fetcher, BASE, 10)
    expected = {
        "robots_delay": ["/robots.txt"],
        "sitemap": ["/robots.txt", "/sitemap.xml"],
        "page": ["/robots.txt", "/sitemap.xml", "/", "/one"],
    }
    assert requests == expected[stage]
    assert not sleeps and outcome.truncated
    assert outcome.deferred_reason == (
        "crawl_delay_exceeds_budget" if stage == "robots_delay" else "rate_limit_deferred"
    )
    if stage == "page":
        assert [(p.url, p.status) for p in outcome.pages] == [(BASE, 200), (BASE + "one", 429)]
    else:
        assert not outcome.pages
    if stage == "sitemap":
        assert outcome.sitemap_truncated


def test_native_fetcher_stops_after_terminal_throttle():
    calls = []
    resolves = []

    def resolver(host):
        resolves.append(host)
        return ["93.184.215.14"]

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(429, headers={"Retry-After": "0"})

    with Fetcher(
        transport=httpx.MockTransport(handler), resolver=resolver, sleep=lambda _: None
    ) as f:
        assert f.fetch(BASE).status == 429
        prior = list(resolves)
        result = f.fetch(BASE + "next")
        assert result.error == "rate_limit_deferred"
        assert resolves == prior and calls == ["/", "/"]


def test_deferred_crawl_persists_partial_evidence(tmp_path, monkeypatch):
    import json

    from lv24_seo.store import Store

    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, text="User-agent: *\nCrawl-delay: 31\n")

    fetcher = Fetcher(
        transport=httpx.MockTransport(handler),
        resolver=lambda _: ["93.184.215.14"],
        sleep=lambda _: pytest.fail("unexpected delay"),
    )
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: fetcher)
    with Store(tmp_path / "seo.sqlite3") as store:
        p = SeoService(_config(), store=store, secrets=SecretStore(env={})).crawl_and_store(
            start_url=BASE, include_observations=True, include_finding_observations=True
        )
        assert p["ok"] and p["meta"]["truncated"]
        assert p["meta"]["deferred_reason"] == "crawl_delay_exceeds_budget"
        assert p["data"]["summary"]["deferred_reason"] == "crawl_delay_exceeds_budget"
        assert p["data"]["observations"]["truncated"]
        assert not p["data"]["finding_observations"]["scope_complete"]
        row = store.conn.execute("SELECT status,stats_json FROM runs").fetchone()
        assert row[0] == "partial"
        assert json.loads(row[1])["deferred_reason"] == "crawl_delay_exceeds_budget"
        assert store.conn.execute("SELECT count(*) FROM pages").fetchone()[0] == 0
    assert calls == ["/robots.txt"]


@pytest.mark.parametrize("delay", [31.0, float("nan"), float("inf"), -1.0])
def test_direct_fetcher_refuses_invalid_or_excessive_pacing(delay):
    with Fetcher(
        transport=httpx.MockTransport(lambda _: pytest.fail("transport")),
        resolver=lambda _: pytest.fail("DNS"),
        sleep=lambda _: pytest.fail("sleep"),
    ) as f:
        f.politeness_delay = delay
        assert f.fetch(BASE).error == "crawl_delay_exceeds_budget"
        assert f.request_count == 0


def test_off_origin_links_do_not_consume_frontier_slots():
    requested = []

    def handler(req):
        requested.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(
                200,
                text=(
                    '<a href="http://example.com/off">HTTP</a>'
                    '<a href="https://example.com:8443/off">Port</a>'
                    '<a href="/leaf">Leaf</a>'
                ),
                headers={"Content-Type": "text/html"},
            )
        assert req.url.path == "/leaf" and req.url.scheme == "https"
        return httpx.Response(200, text="<html><title>Leaf</title></html>")

    with Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver) as f:
        out = _service()._walk_site(f, BASE, 2)
    assert requested == [BASE + "robots.txt", BASE + "sitemap.xml", BASE, BASE + "leaf"]
    assert [page.url for page in out.pages] == [BASE, BASE + "leaf"]
    assert out.graph.nodes == 2
    assert out.graph.inbound[BASE + "leaf"] == 1
    assert not out.truncated and not out.errors and not out.blocked
    assert any("off-origin" in n for n in out.coverage_notes)


@pytest.mark.parametrize("cap", [None, 2])
def test_query_frontier_cap_shared_by_sitemap_and_links(cap):
    requested = []

    def handler(req):
        requested.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(
                200,
                text=(
                    "<urlset><url><loc>https://example.com/filter?q=1</loc></url>"
                    "<url><loc>https://example.com/filter?q=2</loc></url></urlset>"
                ),
            )
        if req.url.path == "/":
            return httpx.Response(
                200,
                text=(
                    '<a href="/filter?q=1">Duplicate</a>'
                    '<a href="/filter?q=3">Third</a><a href="/filter?q=4">Fourth</a>'
                    '<a href="/filter">Plain</a><a href="/other?q=1">Other</a>'
                ),
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(200, text="<html><title>Page</title></html>")

    with Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver) as f:
        out = _service()._walk_site(f, BASE, 10, max_query_variants=cap)
    assert out.sitemap_urls == [BASE + "filter?q=1", BASE + "filter?q=2"]
    assert not out.sitemap_truncated
    assert BASE + "filter" in requested and BASE + "other?q=1" in requested
    assert requested.count(BASE + "filter?q=1") == 1
    assert (BASE + "filter?q=3" in requested) == (cap is None)
    assert (BASE + "filter?q=4" in requested) == (cap is None)
    assert out.truncated == (cap is not None)
    assert any("query-variant" in n for n in out.coverage_notes) == (cap is not None)


@pytest.mark.parametrize("invalid", [0, -1, 1001, True])
def test_invalid_query_cap_rejected_before_fetcher(monkeypatch, invalid):
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: pytest.fail("unexpected fetcher"))
    result = _service().crawl_and_store(start_url=BASE, max_query_variants=invalid)
    assert not result["ok"] and result["error"]["code"] == "INVALID_INPUT"


def test_query_cap_cli_records_partial_run(tmp_path, monkeypatch):
    import json

    from typer.testing import CliRunner

    from lv24_seo.cli.main import app
    from lv24_seo.store import Store

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\n")
        if req.url.path == "/sitemap.xml":
            return httpx.Response(404)
        if req.url.path == "/":
            return httpx.Response(
                200,
                text='<a href="/f?a=1">1</a><a href="/f?a=2">2</a>',
                headers={"Content-Type": "text/html"},
            )
        assert str(req.url) == BASE + "f?a=1"
        return httpx.Response(200, text="<html><title>Page</title></html>")

    fetcher = Fetcher(transport=httpx.MockTransport(handler), resolver=_resolver)
    monkeypatch.setattr("lv24_seo.services.Fetcher", lambda **_: fetcher)
    cfg = tmp_path / "seo.toml"
    cfg.write_text(
        '[project]\nname="Test"\nbase_url="https://example.com/"\n[storage]\ndata_dir="."\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app,
        [
            "crawl",
            "--config",
            str(cfg),
            "--max-query-variants",
            "1",
            "--strict",
            "--observations",
            "--json",
        ],
    )
    assert result.exit_code == 5, result.output
    data = json.loads(result.stdout)
    assert data["meta"]["truncated"] and data["meta"]["query_variant_cap_reached"]
    assert data["meta"]["max_query_variants"] == 1
    assert data["data"]["observations"]["truncated"]
    with Store(tmp_path / "seo.sqlite3") as store:
        row = store.conn.execute("SELECT status,stats_json FROM runs").fetchone()
        assert row[0] == "partial"
        stats = json.loads(row[1])
        assert stats["query_variant_cap_reached"] and stats["max_query_variants"] == 1
