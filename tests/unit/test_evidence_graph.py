"""Typed graph separates observed facts, current triage and historical actions."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.evidence_graph import inspect_evidence_graph
from lv24_seo.analysis.page_policy import FindingCollector
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import FetchResult, RuleContext
from lv24_seo.crawl.rules.rule_canonical_mismatch import RULE as CANONICAL
from lv24_seo.crawl.rules.rule_noindex_on_200 import RULE as NOINDEX
from lv24_seo.store import Store
from lv24_seo.store.finding_resolution import resolve_finding

SITE = "https://example.com"
A = SITE + "/a"
B = SITE + "/b"
C = SITE + "/c"
DAY = datetime(2026, 12, 1, tzinfo=UTC)
RULE = "noindex-on-200"


def evidence(*, previous, external=False, unlisted=False):
    collector = FindingCollector(A, user_agent="test", respect_robots=True)
    pages = []
    for url, target in ((A, B if previous else A), (B, B), (C, A)):
        if url == B and external:
            target = "https://outside.example/hidden"
        if url == B and unlisted:
            target = SITE + "/unlisted"
        robots = '<meta name="robots" content="noindex">' if url == A and previous else ""
        body = (
            f'<html><head><link rel="canonical" href="{target}">{robots}</head><body></body></html>'
        ).encode()
        headers = {"Content-Type": "text/html; charset=utf-8"}
        page = parse_html(url, body, status=200, final_url=url, headers=headers)
        collector.capture(page, FetchResult(url, 200, url, headers=headers, body=body))
        pages.append(page)
    ctx = RuleContext(pages=pages, site_url=SITE)
    ev, _ = collector.finish(
        pages, [*NOINDEX.run(ctx), *CANONICAL.run(ctx)], crawl_incomplete=False
    )
    return ev


def fixture(tmp_path, *, external=False, unlisted=False, receipt=True):
    db = tmp_path / "seo.sqlite3"
    with Store(db) as store:
        ids = []
        for i in range(2):
            when = DAY + timedelta(seconds=i * 10)
            ids.append(
                store.record_run(
                    "crawl",
                    "property",
                    "ok",
                    started_at=when,
                    finished_at=when + timedelta(seconds=1),
                    stats={
                        "errors": 0,
                        "blocked": 0,
                        "truncated": False,
                        "finding_observations": evidence(
                            previous=i == 0, external=external, unlisted=unlisted
                        ),
                    },
                )
            )
        store.upsert_issue(
            RULE,
            "high",
            "property",
            A,
            {"private_detail": "not exported"},
            seen_at=DAY + timedelta(seconds=1),
        )
        issue = store.list_issues("property", state=None)[0]["id"]
        store.upsert_task(
            "crawl",
            "property",
            A,
            RULE,
            state="in_progress",
            payload={"private_payload": "not exported"},
            seen_at=DAY + timedelta(seconds=2),
        )
        task = store.list_tasks(property_id="property", state=None)[0]["id"]
        store.upsert_task("crawl", "different-property", A, RULE)
        store.upsert_task("crawl", "property", "https://outside.example/hidden", RULE)
    if receipt:
        p = resolve_finding(db, *ids, issue, task_id=task)["data"]
        resolve_finding(
            db, *ids, issue, task_id=task, allow_write=True, expected_sha256=p["plan_sha256"]
        )
    return db, ids, issue, task


def test_graph_receipt_and_distinct_provenance(tmp_path):
    db, ids, issue, task = fixture(tmp_path)
    before = db.read_bytes()
    p = inspect_evidence_graph(db, *ids, A, strict=True)
    assert envelope_exit_code(p) == 0
    data = p["data"]
    nodes = {n["id"]: n for n in data["nodes"]}
    assert len(nodes) == len(data["nodes"])
    assert all(e["source"] in nodes and e["target"] in nodes for e in data["edges"])
    assert {n["url"] for n in nodes.values() if n["type"] == "page"} == {A, B, C}
    assert [n["current_state"] for n in nodes.values() if n["type"] == "issue"] == ["fixed"]
    assert [n["current_state"] for n in nodes.values() if n["type"] == "task"] == ["verified"]
    assert data["counts"]["node_types"]["resolution_receipt"] == 1
    assert [n["issue_id"] for n in nodes.values() if n["type"] == "issue"] == [issue]
    assert [n["task_id"] for n in nodes.values() if n["type"] == "task"] == [task]
    assert {e["type"] for e in data["edges"]} >= {
        "canonical_declared",
        "rule_observation",
        "recorded_issue_resolution",
        "recorded_task_verification",
        "receipt_uses_run",
        "shares_local_task_identity",
    }
    assert {
        e["observation"]
        for e in data["edges"]
        if e["type"] == "rule_observation"
        and nodes[e["target"]].get("url") == A
        and nodes[e["target"]].get("rule_id") == RULE
    } == {"fail", "pass"}
    assert "private_payload" not in json.dumps(p)
    assert "private_detail" not in json.dumps(p)
    assert inspect_evidence_graph(db, *ids, A, strict=True) == p
    assert db.read_bytes() == before
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
        store.upsert_task("crawl", "property", A, RULE)
    historical = inspect_evidence_graph(db, *ids, A)["data"]
    assert [n["current_state"] for n in historical["nodes"] if n["type"] == "issue"] == ["open"]
    assert historical["counts"]["node_types"]["resolution_receipt"] == 1


def test_depth_and_page_cap(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    root = inspect_evidence_graph(db, *ids, A, depth=0, strict=True)
    assert root["data"]["counts"]["node_types"]["page"] == 1
    assert root["data"]["counts"]["boundary_declarations"] > 0
    assert envelope_exit_code(root) == 0
    capped = inspect_evidence_graph(db, *ids, A, limit=1, strict=True)
    assert capped["data"]["counts"]["page_limit_reached"]
    assert envelope_exit_code(capped) == 5


def test_cross_origin_reference_not_joined_and_unlisted_unknown(tmp_path):
    db, ids, _, _ = fixture(tmp_path, external=True, receipt=False)
    p = inspect_evidence_graph(db, *ids, A, depth=3)
    assert p["data"]["counts"]["outside_origin_declarations"] == 2
    assert "outside.example" not in json.dumps(p)
    with pytest.raises(SeoError, match="origin"):
        inspect_evidence_graph(db, *ids, "https://outside.example/hidden")
    with pytest.raises(SeoError, match="not listed"):
        inspect_evidence_graph(db, *ids, SITE + "/unknown")


def test_unlisted_same_origin_leaf_is_unknown(tmp_path):
    db, ids, _, _ = fixture(tmp_path, unlisted=True, receipt=False)
    p = inspect_evidence_graph(db, *ids, A, depth=3, strict=True)
    leaf = next(n for n in p["data"]["nodes"] if n.get("url") == SITE + "/unlisted")
    assert leaf["type"] == "page" and leaf["listed_in_runs"] == []
    assert p["data"]["counts"]["unobserved_page_run_pairs"] >= 2
    assert envelope_exit_code(p) == 5


def test_task_bound_and_tampered_receipt(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    with Store(db) as store:
        for i in range(7):
            store.upsert_task(f"extra{i}", "property", A, RULE)
    p = inspect_evidence_graph(db, *ids, A, strict=True)
    assert p["data"]["counts"]["omitted_tasks"] == 3
    assert envelope_exit_code(p) == 5
    with Store(db) as store:
        store.conn.execute("UPDATE finding_resolution_events SET plan_json='{}'")
        store.conn.commit()
    with pytest.raises(SeoError, match=r"profile|fingerprint"):
        inspect_evidence_graph(db, *ids, A)


def test_cli_read_only(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before = db.read_bytes()
    result = CliRunner().invoke(
        app,
        [
            "report",
            "evidence-graph",
            "--previous-run",
            str(ids[0]),
            "--current-run",
            str(ids[1]),
            "--url",
            A,
            "--config",
            str(cfg),
            "--strict",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == inspect_evidence_graph(db, *ids, A)["data"]
    assert db.read_bytes() == before
