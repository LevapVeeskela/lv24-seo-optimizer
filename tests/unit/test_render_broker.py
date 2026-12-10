"""Offline resource allowlist and budget, not browser isolation."""

import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from lv24_seo.core.errors import SeoError
from lv24_seo.crawl import render_broker as rb
from lv24_seo.crawl.models import FetchResult

ROOT = "https://example.com/"
SCRIPT = ROOT + "hydrate.js"


def resource(url=ROOT, kind="document", mime="text/html", body=b"<html></html>", **kw):
    fields = {
        "url": url,
        "status": 200,
        "final_url": url,
        "body": body,
        "headers": {
            "Content-Type": mime,
            "Set-Cookie": "secret",
            "Location": "https://other.invalid",
        },
    }
    fields.update(kw)
    result = FetchResult(**fields)
    return result, kind, hashlib.sha256(body).hexdigest()


def script(body=b"document.title='hydrated';"):
    return resource(SCRIPT, "script", "application/javascript", body)


def decision(broker, **kw):
    fields = {
        "method": "GET",
        "url": ROOT,
        "resource_type": "document",
        "main_frame": True,
        "navigation": True,
    }
    fields.update(kw)
    return broker.decide(**fields)


def test_exact_replay_and_sanitized_headers():
    root = resource()
    broker = rb.ReplayBroker(ROOT, [root, script()])
    root[0].body = b"changed"
    result = decision(broker)
    assert result.reason == "approved" and result.response.body == b"<html></html>"
    assert result.response.headers() == {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": rb._CSP,
    }
    assert decision(
        broker, url=SCRIPT, resource_type="script", navigation=False
    ).response.body.startswith(b"document")
    assert not broker.incomplete


@pytest.mark.parametrize(
    "patch",
    [
        {"method": "POST"},
        {"main_frame": False},
        {"navigation": False},
        {"url": ROOT + "?new=1"},
        {"url": "http://127.0.0.1/"},
        {"url": "http://[::1]/"},
        {"url": "file:///tmp/x"},
        {"url": "data:text/html,test"},
        {"url": "https://outside.invalid/"},
        {"url": SCRIPT, "resource_type": "document"},
        {"url": SCRIPT, "resource_type": "xhr", "navigation": False},
        {"url": SCRIPT, "resource_type": "script", "navigation": True},
        {"url": SCRIPT, "resource_type": "script", "navigation": False, "main_frame": False},
    ],
)
def test_request_refusal_marks_incomplete(patch):
    broker = rb.ReplayBroker(ROOT, [resource(), script()])
    assert decision(broker, **patch).response is None
    assert broker.incomplete


@pytest.mark.parametrize(
    "item",
    [
        resource(url="https://other.invalid/"),
        resource(url="https://user:pass@example.com/"),
        resource(url=ROOT + "#fragment"),
        resource(status=301),
        resource(error="blocked_private"),
        resource(final_url=ROOT + "other"),
        resource(redirect_chain=[ROOT, ROOT + "other"]),
        resource(downgraded=True),
        resource(mime="text/plain"),
        resource(mime="text/html; charset=latin-1"),
        resource(body=b"\xff"),
        resource(body=b""),
        resource(headers={"Content-Type": "text/html", "content-type": "text/html"}),
    ],
)
def test_invalid_resource_is_rejected(item):
    with pytest.raises(SeoError):
        rb.ReplayBroker(ROOT, [item])


def test_hash_duplicates_root_and_budgets(monkeypatch):
    item, kind, _ = resource()
    with pytest.raises(SeoError, match="SHA-256"):
        rb.ReplayBroker(ROOT, [(item, kind, "0" * 64)])
    with pytest.raises(SeoError, match="identity"):
        rb.ReplayBroker(ROOT, [resource(), resource()])
    with pytest.raises(SeoError, match="root"):
        rb.ReplayBroker(ROOT, [script()])
    monkeypatch.setattr(rb, "MAX_RESOURCE_BYTES", 1)
    with pytest.raises(SeoError, match="body"):
        rb.ReplayBroker(ROOT, [resource()])
    monkeypatch.setattr(rb, "MAX_RESOURCE_BYTES", 500000)
    monkeypatch.setattr(rb, "MAX_BUNDLE_BYTES", 20)
    with pytest.raises(SeoError, match="aggregate"):
        rb.ReplayBroker(ROOT, [resource(), script()])
    monkeypatch.setattr(rb, "MAX_BUNDLE_BYTES", 2000000)
    monkeypatch.setattr(rb, "MAX_RESOURCES", 1)
    with pytest.raises(SeoError, match="count"):
        rb.ReplayBroker(ROOT, [resource(), script()])


def test_budget_is_shared_under_concurrency(monkeypatch):
    monkeypatch.setattr(rb, "MAX_REQUESTS", 4)
    broker = rb.ReplayBroker(ROOT, [resource()])
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: decision(broker), range(12)))
    assert sum(r.response is not None for r in results) == 4
    assert all(r.reason in {"approved", "request_budget"} for r in results)
    assert broker.incomplete


def test_repeated_resource_delivery_has_byte_cap(monkeypatch):
    monkeypatch.setattr(rb, "MAX_SERVED_BYTES", len(b"<html></html>"))
    broker = rb.ReplayBroker(ROOT, [resource()])
    assert decision(broker).response is not None
    assert decision(broker).reason == "byte_budget"
    assert broker.incomplete
