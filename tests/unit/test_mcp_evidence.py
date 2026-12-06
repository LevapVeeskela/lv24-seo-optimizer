"""Real MCP dispatch for the new bounded analysis modes; no network."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import cast

import pytest

from lv24_seo.core.envelope import ok
from lv24_seo.mcp import evidence
from lv24_seo.mcp.server import create_server
from lv24_seo.services import SeoService
from lv24_seo.store import Store
from lv24_seo.store.datasets import DatasetIdentity

SITE = "https://example.com"


def call(server, **args):
    result = asyncio.run(server.call_tool("seo_evidence_analysis", args))
    return json.loads(result.content[0].text)


class Service:
    pass


def document(title="Example"):
    return f"<html><head><title>{title}</title></head><body><h1>Title</h1></body></html>"


def test_content_and_regression():
    server = create_server(cast(SeoService, Service()))
    result = call(server, mode="content", html="<h2>Question?</h2><p>Answer</p>")
    assert result["data"]["signals"]["adjacent_paragraphs"] == 1
    result = call(
        server,
        mode="html_regression",
        baseline_html=document(),
        candidate_html=document(""),
    )
    assert result["data"]["state"] == "failed"
    assert result["meta"]["gate_exit_code"] == 6
    result = call(
        server, mode="schema_regression", baseline_html=document(), candidate_html="<p>Unclosed"
    )
    assert result["data"]["state"] == "unknown"
    assert result["meta"]["gate_exit_code"] == 5


def test_network_modes_delegate_to_bounded_inspectors(monkeypatch):
    calls = []

    def inspect(url, *, strict):
        calls.append((url, strict))
        return ok({"state": "observed"})

    monkeypatch.setattr(evidence, "inspect_geo", inspect)
    monkeypatch.setattr(evidence, "inspect_content_url", inspect)
    server = create_server(cast(SeoService, Service()))
    assert call(server, mode="policy", url=SITE, strict=True)["ok"]
    assert call(server, mode="content", url=SITE + "/page")["ok"]
    assert calls == [(SITE, True), (SITE + "/page", False)]


def test_manifest_modes():
    server = create_server(cast(SeoService, Service()))
    cluster = {
        "version": 1,
        "origin": SITE,
        "hubs": {"SEO": SITE},
        "pages": [{"url": SITE, "cluster": "SEO", "links": None}],
    }
    result = call(server, mode="clusters", manifest=cluster, strict=True)
    assert result["data"]["counts"]["unknown_sources"] == 1
    topic = {
        "version": 1,
        "site": {"origin": SITE, "pages": [{"url": SITE, "headings": []}]},
        "competitors": [],
    }
    result = call(server, mode="topics", manifest=topic)
    assert result["data"]["counts"]["pages"] == 1


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "policy"},
        {"mode": "content", "url": SITE, "html": "x"},
        {"mode": "content", "html": "x" * 500001},
        {"mode": "topics", "manifest": {}, "url": SITE},
        {"mode": "decay", "previous": "a" * 64},
        {"mode": "clusters", "manifest": {}, "fail_on": "low"},
    ],
)
def test_invalid_arguments(args):
    result = call(create_server(cast(SeoService, Service())), **args)
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_INPUT"


def test_decay_uses_existing_store_only(tmp_path):
    service = Service()
    result = call(
        create_server(cast(SeoService, service)), mode="decay", previous="a" * 64, current="b" * 64
    )
    assert result["error"]["code"] == "UPSTREAM_UNAVAILABLE"
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        service._store = store
        identity = DatasetIdentity.gsc("sc-domain:example.com", ("page",))
        ids = []
        for start, end, clicks in ((1, 7, 100), (8, 14, 50)):
            ids.append(
                store.record_gsc_collection(
                    dataset_id=identity.fingerprint,
                    identity=identity.to_dict(),
                    start=date(2026, 11, start),
                    end=date(2026, 11, end),
                    rows=[{"page": SITE, "clicks": clicks, "impressions": 1000}],
                    metadata={
                        "fetched_at": "2026-11-20T12:00:00+00:00",
                        "truncated": False,
                        "observed_count": 1,
                        "row_cap": 100,
                        "sampled": False,
                        "response_aggregation": "byPage",
                    },
                )
            )
        result = call(
            create_server(cast(SeoService, service)), mode="decay", previous=ids[0], current=ids[1]
        )
        assert result["ok"] is True, result
        assert result["data"]["declining_pages"][0]["lost_clicks"] == 50
