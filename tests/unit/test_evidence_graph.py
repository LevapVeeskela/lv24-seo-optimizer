"""Typed graph separates observed facts, current triage and historical actions."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.action_plan import build_action_plan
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


def _selection(plan, ids):
    return {
        "version": 1,
        "graph_sha256": plan["graph_sha256"],
        "catalogue_sha256": plan["catalogue_sha256"],
        "action_ids": ids,
    }


def test_action_plan_read_only_and_validated_proposal(tmp_path):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    before = db.read_bytes()
    p = build_action_plan(db, *ids, A, strict=True)
    data = p["data"]
    assert envelope_exit_code(p) == 0
    assert data["proposal_validated"] is False
    assert data["execution_authorized"] is False
    assert data["budget"]["writes"] == 0 and data["budget"]["model_calls"] == 0
    assert len(data["candidates"]) == 2
    assert data["candidates"][0]["kind"] == "review_observed_failure"
    action = next(a for a in data["candidates"] if a["kind"] == "review_resolution_candidate")
    assert action["human_review_required"] and not action["execution_authorized"]
    assert len(action["evidence_edge_ids"]) == 3
    proposal = json.dumps(_selection(data, [action["id"]])).encode()
    validated = build_action_plan(db, *ids, A, proposal=proposal, strict=True)["data"]
    assert validated["proposal_validated"]
    assert validated["selected_actions"] == [action]
    assert validated["execution_authorized"] is False
    assert db.read_bytes() == before
    assert build_action_plan(db, *ids, A, strict=True) == p


@pytest.mark.parametrize(
    "attack", ["command", "extra_arg", "unknown", "duplicate", "oversized", "stale", "wrong_budget"]
)
def test_agent_proposal_rejects_escalation(tmp_path, attack):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    plan = build_action_plan(db, *ids, A)["data"]
    action = plan["candidates"][0]["id"]
    proposal = _selection(plan, [action])
    if attack == "command":
        proposal["command"] = "run arbitrary shell command"
    if attack == "extra_arg":
        proposal["action_ids"] = [{"id": action, "allow_write": True}]
    if attack == "unknown":
        proposal["action_ids"] = ["f" * 64]
    if attack == "duplicate":
        proposal["action_ids"] = [action, action]
    if attack == "oversized":
        proposal["action_ids"] = [action] * 21
    if attack == "stale":
        proposal["graph_sha256"] = "0" * 64
    if attack == "wrong_budget":
        proposal["catalogue_sha256"] = "0" * 64
    before = db.read_bytes()
    with pytest.raises(SeoError):
        build_action_plan(db, *ids, A, proposal=json.dumps(proposal).encode())
    assert db.read_bytes() == before


def test_stale_local_state_and_protected_issue(tmp_path):
    db, ids, issue, _ = fixture(tmp_path, receipt=False)
    plan = build_action_plan(db, *ids, A)["data"]
    proposal = json.dumps(_selection(plan, [plan["candidates"][0]["id"]])).encode()
    with Store(db) as store:
        store.set_issue_state(issue, "ignored")
    with pytest.raises(SeoError, match="stale"):
        build_action_plan(db, *ids, A, proposal=proposal)
    assert all(
        a["kind"] != "review_resolution_candidate"
        for a in build_action_plan(db, *ids, A)["data"]["candidates"]
    )


def test_budget_omissions_and_unknown_evidence(tmp_path):
    db, ids, _, _ = fixture(tmp_path, unlisted=True, receipt=False)
    p = build_action_plan(db, *ids, A, depth=3, max_actions=1, strict=True)
    assert envelope_exit_code(p) == 5
    assert p["data"]["candidate_count"] > 1
    assert p["data"]["omitted_actions"] > 0
    assert p["data"]["candidates"][0]["kind"] == "review_observed_failure"
    full = build_action_plan(db, *ids, A, depth=3)["data"]["candidates"]
    assert any(a["kind"] == "collect_missing_evidence" for a in full)
    assert all(a["kind"] != "review_resolution_candidate" for a in full)
    assert all(a["kind"] != "review_resolution_candidate" for a in p["data"]["candidates"])
    assert not p["data"]["execution_authorized"]


def test_current_failure_and_historical_receipt(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
        store.upsert_task("crawl", "property", A, RULE)
    historical = build_action_plan(db, *ids, A)["data"]
    kinds = {a["kind"] for a in historical["candidates"]}
    assert "review_historical_receipt" in kinds
    with Store(db) as store:
        when = DAY + timedelta(seconds=20)
        newest = store.record_run(
            "crawl",
            "property",
            "ok",
            started_at=when,
            finished_at=when + timedelta(seconds=1),
            stats={
                "errors": 0,
                "blocked": 0,
                "truncated": False,
                "finding_observations": evidence(previous=True),
            },
        )
    p = build_action_plan(db, ids[1], newest, A, max_actions=1, strict=True)
    assert p["data"]["candidate_count"] == 3
    assert p["data"]["omitted_actions"] == 2
    assert p["data"]["candidates"][0]["kind"] == "review_observed_failure"
    assert envelope_exit_code(p) == 5


def test_action_plan_cli_proposal(tmp_path):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    args = [
        "report",
        "action-plan",
        "--previous-run",
        str(ids[0]),
        "--current-run",
        str(ids[1]),
        "--url",
        A,
        "--config",
        str(cfg),
        "--json",
    ]
    before = db.read_bytes()
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    p = json.loads(result.stdout)["data"]
    selection = tmp_path / "proposal.json"
    selection.write_text(json.dumps(_selection(p, [p["candidates"][0]["id"]])), encoding="utf-8")
    checked = CliRunner().invoke(app, [*args, "--proposal", str(selection)])
    assert checked.exit_code == 0, checked.output
    assert json.loads(checked.stdout)["data"]["proposal_validated"]
    assert db.read_bytes() == before


@pytest.mark.parametrize(
    "attack",
    [
        "none",
        "tool",
        "duplicate",
        "unknown",
        "length",
        "usage",
        "redirect",
        "extra",
        "stale",
        "boolean",
        "wrong_model",
        "missing_usage",
        "markdown_fence",
        "unsupported_format",
        "large_response",
        "duplicate_key",
        "timeout",
        "compressed",
        "prompt_budget",
    ],
)
def test_local_review_adapter(tmp_path, monkeypatch, attack):
    import httpx

    from lv24_seo.analysis.local_review import review_with_local_model

    db, ids, issue, _ = fixture(tmp_path, receipt=False)
    requests = []

    def handler(req):
        requests.append(req)
        assert str(req.url) == "http://127.0.0.1:1234/v1/chat/completions"
        body = json.loads(req.content)
        assert set(body) == {
            "model",
            "messages",
            "max_tokens",
            "temperature",
            "stream",
            "response_format",
        }
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == 256
        assert A not in req.content.decode()
        assert "private_payload" not in req.content.decode()
        if attack == "unsupported_format":
            return httpx.Response(400, json={"error": "unsupported response_format"})
        if attack == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.com"})
        if attack == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=req)
        if attack == "large_response":
            return httpx.Response(200, stream=httpx.ByteStream(b"x" * 64001))
        if attack == "compressed":
            return httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"bad")
            )
        content = {"selection": [1]}
        if attack == "boolean":
            content = {"selection": [True]}
        if attack == "duplicate":
            content = {"selection": [1, 1]}
        if attack == "unknown":
            content = {"selection": [99]}
        if attack == "extra":
            content["command"] = "write"
        message = {"role": "assistant", "content": json.dumps(content)}
        if attack == "markdown_fence":
            message["content"] = '```json\n{"selection":[1]}\n```'
        if attack == "duplicate_key":
            message["content"] = '{"selection":[1],"selection":[2]}'
        if attack == "tool":
            message["tool_calls"] = [{"id": "bad"}]
        if attack == "stale":
            with Store(db) as store:
                store.set_issue_state(issue, "ignored")
        data = {
            "model": "mock",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "length" if attack == "length" else "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 999 if attack == "usage" else 10,
                "total_tokens": 1099 if attack == "usage" else 110,
            },
        }
        if attack == "wrong_model":
            data["model"] = "other"
        if attack == "missing_usage":
            del data["usage"]
        if attack == "prompt_budget":
            data["usage"] = {"prompt_tokens": 4097, "completion_tokens": 10, "total_tokens": 4107}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        ),
    )
    before = db.read_bytes()
    if attack == "none":
        p = review_with_local_model(db, *ids, A, model="mock", strict=True)
        assert p["data"]["proposal_validated"]
        assert not p["data"]["execution_authorized"]
        assert p["data"]["budget"]["model_calls"] == 1
        assert p["data"]["budget"]["writes"] == 0
        assert p["meta"]["request_count"] == 1
        assert p["data"]["local_model"]["usage"]["completion_tokens"] == 10
    else:
        with pytest.raises(SeoError):
            review_with_local_model(db, *ids, A, model="mock")
    assert len(requests) == 1
    if attack != "stale":
        assert db.read_bytes() == before


def test_local_review_strict_incomplete_skips_request(tmp_path, monkeypatch):
    from lv24_seo.analysis.local_review import review_with_local_model

    db, ids, _, _ = fixture(tmp_path, unlisted=True, receipt=False)

    def unexpected():
        pytest.fail("strict incomplete evidence must not invoke model")

    monkeypatch.setattr("lv24_seo.analysis.local_review._client", unexpected)
    before = db.read_bytes()
    p = review_with_local_model(db, *ids, A, model="mock", depth=3, strict=True)
    assert p["data"]["local_model"]["status"] == "skipped_strict_incomplete"
    assert p["data"]["budget"]["model_calls"] == 0
    assert envelope_exit_code(p) == 5
    assert db.read_bytes() == before


def test_local_review_cli_option_validation(tmp_path):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    args = [
        "report",
        "action-plan",
        "--previous-run",
        str(ids[0]),
        "--current-run",
        str(ids[1]),
        "--url",
        A,
        "--config",
        str(cfg),
        "--json",
    ]
    before = db.read_bytes()
    for extra in (
        ["--local-port", "1234"],
        ["--local-model", "mock", "--proposal", "missing.json"],
    ):
        result = CliRunner().invoke(app, [*args, *extra])
        assert result.exit_code == 2, result.output
    assert db.read_bytes() == before


def test_persistent_index_preview_build_search(tmp_path):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    before = db.read_bytes()
    preview = build_knowledge_index(db, *ids, A, index=index)["data"]
    assert not index.exists()
    assert preview["created"] is False
    sha = preview["graph_sha256"]
    with pytest.raises(SeoError):
        build_knowledge_index(db, *ids, A, index=index, allow_write=True)
    created = build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    assert created["data"]["created"]
    original = index.read_bytes()
    found = search_knowledge_index(index, "noindex", expected_sha256=sha, source_db=db)["data"]
    assert found["source_state"] == "matched"
    assert any(hit["node"].get("rule_id") == RULE for hit in found["hits"])
    assert db.read_bytes() == before and index.read_bytes() == original
    with pytest.raises(SeoError):
        build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    assert index.read_bytes() == original


def test_index_stale_snapshot_and_literal_query(tmp_path):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
    with pytest.raises(SeoError, match="source graph changed"):
        search_knowledge_index(index, "noindex", expected_sha256=sha, source_db=db)
    p = search_knowledge_index(index, '") OR * NEAR(noindex', expected_sha256=sha)
    assert p["data"]["source_state"] == "unverified"
    assert any(h["node"].get("rule_id") == RULE for h in p["data"]["hits"])
    with pytest.raises(SeoError, match="mismatch"):
        search_knowledge_index(index, "noindex", expected_sha256="0" * 64)


def test_index_caps_and_tamper(tmp_path):
    import sqlite3

    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    p = search_knowledge_index(index, "page", expected_sha256=sha, limit=1, strict=True)
    assert p["meta"]["total"] > 1 and len(p["data"]["hits"]) == 1
    assert envelope_exit_code(p) == 5
    with sqlite3.connect(index) as conn:
        conn.execute("UPDATE search SET body='tampered' WHERE rowid=1")
    with pytest.raises(SeoError, match="differs"):
        search_knowledge_index(index, "page", expected_sha256=sha)


def test_index_publication_race_no_overwrite(tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    before = db.read_bytes()

    def collide(src, dest):
        dest.write_bytes(b"concurrent owner")
        raise FileExistsError("synthetic collision")

    monkeypatch.setattr("lv24_seo.analysis.knowledge_index.os.link", collide)
    with pytest.raises(SeoError):
        build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    assert index.read_bytes() == b"concurrent owner"
    assert db.read_bytes() == before
    assert not list(tmp_path.glob(".lv24-index-*"))


def test_index_strict_incomplete_and_stale_preview(tmp_path):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index

    db, ids, _, _ = fixture(tmp_path, unlisted=True, receipt=False)
    index = tmp_path / "knowledge.sqlite3"
    p = build_knowledge_index(db, *ids, A, index=index, depth=3, strict=True)
    assert envelope_exit_code(p) == 5
    sha = p["data"]["graph_sha256"]
    with pytest.raises(SeoError, match="strict"):
        build_knowledge_index(
            db, *ids, A, index=index, depth=3, strict=True, allow_write=True, expected_sha256=sha
        )
    with pytest.raises(SeoError, match="changed"):
        build_knowledge_index(
            db, *ids, A, index=index, depth=3, allow_write=True, expected_sha256="0" * 64
        )
    assert not index.exists()


def test_index_cli_roundtrip(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    before = db.read_bytes()
    args = [
        "report",
        "knowledge-index",
        "--previous-run",
        str(ids[0]),
        "--current-run",
        str(ids[1]),
        "--url",
        A,
        "--index",
        str(index),
        "--config",
        str(cfg),
        "--json",
    ]
    preview = CliRunner().invoke(app, args)
    assert preview.exit_code == 0, preview.output
    assert not index.exists()
    sha = json.loads(preview.stdout)["data"]["graph_sha256"]
    applied = CliRunner().invoke(app, [*args, "--allow-write", "--graph-sha256", sha])
    assert applied.exit_code == 0, applied.output
    original = index.read_bytes()
    result = CliRunner().invoke(
        app,
        [
            "report",
            "knowledge-search",
            "--index",
            str(index),
            "--graph-sha256",
            sha,
            "--query",
            "noindex",
            "--verify-source",
            "--config",
            str(cfg),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["source_state"] == "matched"
    assert db.read_bytes() == before and index.read_bytes() == original


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_index_rejects_source_and_reserved_sidecars(tmp_path, suffix):
    from pathlib import Path

    from lv24_seo.analysis.knowledge_index import build_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    before = db.read_bytes()
    with pytest.raises(SeoError, match="source database"):
        build_knowledge_index(db, *ids, A, index=Path(str(db) + suffix))
    assert db.read_bytes() == before


def test_index_rejects_existing_sidecar(tmp_path):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    sidecar = tmp_path / "knowledge.sqlite3-wal"
    sidecar.write_bytes(b"untouched")
    with pytest.raises(SeoError, match="sidecar"):
        build_knowledge_index(db, *ids, A, index=index)
    assert sidecar.read_bytes() == b"untouched"
    sidecar.unlink()
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    original = index.read_bytes()
    sidecar.write_bytes(b"untouched")
    with pytest.raises(SeoError, match="sidecars"):
        search_knowledge_index(index, "page", expected_sha256=sha)
    assert index.read_bytes() == original and sidecar.read_bytes() == b"untouched"


def test_semantic_knowledge_search_is_opt_in_and_read_only(tmp_path, monkeypatch):
    import httpx

    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    preview = build_knowledge_index(db, *ids, A, index=index)["data"]
    sha = preview["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    before = db.read_bytes(), index.read_bytes()
    calls = []

    def handler(req):
        assert str(req.url) == "http://127.0.0.1:1234/v1/embeddings"
        body = json.loads(req.content)
        assert set(body) == {"model", "input"} and body["model"] == "mock"
        calls.extend(body["input"])
        values = [[1, 0] if "noindex" in text else [0, 1] for text in body["input"]]
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                json.dumps(
                    {
                        "model": "mock",
                        "data": [{"index": i, "embedding": v} for i, v in enumerate(values)],
                    }
                ).encode()
            ),
        )

    monkeypatch.setattr(
        "lv24_seo.analysis.retrieval._local_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler), trust_env=False),
    )
    baseline = search_knowledge_index(index, "noindex", expected_sha256=sha, source_db=db)
    assert not calls and "ranking_profile" not in baseline["data"]
    result = search_knowledge_index(
        index, "noindex", expected_sha256=sha, source_db=db, model="mock", limit=3
    )
    assert result["data"]["source_state"] == "matched"
    assert result["data"]["ranking_profile"] == "knowledge_cosine_v1"
    assert result["data"]["embedding_dimensions"] == 2
    assert result["data"]["model_promotion_authorized"] is False
    assert result["meta"]["request_count"] > 0
    assert len(calls) == preview["node_count"] + 1 and calls[-1] == "noindex"
    assert any(h["node"].get("rule_id") == RULE for h in result["data"]["hits"])
    assert not any("example.com" in text for text in calls)
    fused = search_knowledge_index(
        index, "noindex", expected_sha256=sha, model="mock", hybrid=True, limit=3
    )
    assert fused["data"]["ranking_profile"] == "knowledge_rrf_k60_v1"
    assert fused["meta"]["total"] == preview["node_count"]
    cli = CliRunner().invoke(
        app,
        [
            "report",
            "knowledge-search",
            "--index",
            str(index),
            "--graph-sha256",
            sha,
            "--query",
            "noindex",
            "--limit",
            "3",
            "--local-embedding-model",
            "mock",
            "--hybrid",
            "--json",
        ],
    )
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.stdout)["data"] == fused["data"]
    assert before == (db.read_bytes(), index.read_bytes())


def test_semantic_documents_omit_url_authority_query_and_fragment():
    from lv24_seo.analysis.knowledge_index import _semantic_documents

    rows = _semantic_documents(
        {
            "data": {
                "nodes": [
                    {
                        "id": "p",
                        "type": "page",
                        "url": "https://alice:secret@example.com/product?a=token#hidden",
                    }
                ]
            }
        }
    )
    assert rows == [{"id": "p", "text": "page product"}]


def test_semantic_bounds_and_source_fail_before_encoding(tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    monkeypatch.setattr(
        "lv24_seo.analysis.knowledge_index._embedding",
        lambda *args: pytest.fail("unexpected model call"),
    )
    with pytest.raises(SeoError, match="requires an explicit"):
        search_knowledge_index(index, "noindex", expected_sha256=sha, hybrid=True)
    with pytest.raises(SeoError, match="requires an explicit"):
        search_knowledge_index(index, "noindex", expected_sha256=sha, port=1234)
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.knowledge_index.MAX_SEMANTIC_NODES", 1)
        with pytest.raises(SeoError, match="select a smaller graph"):
            search_knowledge_index(index, "noindex", expected_sha256=sha, model="mock")
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
    with pytest.raises(SeoError, match="source graph changed"):
        search_knowledge_index(index, "noindex", expected_sha256=sha, model="mock", source_db=db)


def test_persistent_vectors_preview_create_search_and_refuse_tamper(tmp_path, monkeypatch):
    import hashlib

    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index
    from lv24_seo.analysis.knowledge_vectors import build_vectors

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    cache = tmp_path / "vectors.json"
    preview = build_knowledge_index(db, *ids, A, index=index)["data"]
    sha = preview["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    before = db.read_bytes(), index.read_bytes()
    calls = []

    def encoder(inputs, model, port):
        calls.append(inputs)
        assert model == "mock" and port == 1234
        return [[1.0, 0.0] if "noindex" in text else [0.0, 1.0] for text in inputs], 1, 2

    monkeypatch.setattr("lv24_seo.analysis.knowledge_vectors._encode_inputs", encoder)
    args = {"graph_sha256": sha, "model": "mock"}
    p = build_vectors(index, cache, **args)
    assert not p["data"]["created"] and not cache.exists() and not calls
    p = build_vectors(index, cache, **args, allow_write=True)
    raw = cache.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert p["data"]["vector_sha256"] == digest
    assert len(calls[0]) == preview["node_count"]
    opts = {"expected_sha256": sha, "model": "mock", "vector_cache": cache, "vector_sha256": digest}
    found = search_knowledge_index(index, "noindex", **opts, source_db=db, hybrid=True)
    assert found["data"]["compatibility_probe"] == "passed"
    assert found["data"]["source_state"] == "matched"
    assert len(calls) == 2 and len(calls[-1]) == 2
    assert found["meta"]["request_count"] == 1
    assert before == (db.read_bytes(), index.read_bytes()) and cache.read_bytes() == raw
    with pytest.raises(SeoError):
        build_vectors(index, cache, **args, allow_write=True)
    with pytest.raises(SeoError, match="identity mismatch"):
        search_knowledge_index(index, "noindex", **{**opts, "model": "other"})
    assert len(calls) == 2
    cache.write_bytes(raw + b" ")
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        search_knowledge_index(index, "noindex", **opts)
    assert len(calls) == 2
    cache.write_bytes(raw)
    monkeypatch.setattr(
        "lv24_seo.analysis.knowledge_vectors._encode_inputs",
        lambda inputs, model, port: ([[0.6, 0.8], [1.0, 0.0]], 1, 2),
    )
    with pytest.raises(SeoError, match="compatibility probe"):
        search_knowledge_index(index, "noindex", **opts)


def test_vector_cli_preview_and_invalid_confirmation(tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index

    db, ids, _, _ = fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    output = tmp_path / "vectors.json"
    sha = build_knowledge_index(db, *ids, A, index=index)["data"]["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    monkeypatch.setattr(
        "lv24_seo.analysis.knowledge_vectors._encode_inputs",
        lambda *args: pytest.fail("unexpected encoding"),
    )
    args = [
        "report",
        "knowledge-vectors",
        "--index",
        str(index),
        "--output",
        str(output),
        "--local-embedding-model",
        "mock",
        "--graph-sha256",
        sha,
        "--json",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert not json.loads(result.stdout)["data"]["created"] and not output.exists()
    result = CliRunner().invoke(app, [*args, "--graph-sha256", "0" * 64, "--allow-write"])
    assert result.exit_code == 2 and not output.exists()


def test_multi_graph_global_corpus_and_provenance(tmp_path, monkeypatch):
    import hashlib

    from lv24_seo.analysis.knowledge_index import build_knowledge_index
    from lv24_seo.analysis.multi_graph import search_graphs

    db, ids, _, _ = fixture(tmp_path)
    entries = []
    for label, root in (("a", A), ("b", B)):
        index = tmp_path / (label + ".sqlite3")
        sha = build_knowledge_index(db, *ids, root, index=index)["data"]["graph_sha256"]
        build_knowledge_index(db, *ids, root, index=index, allow_write=True, expected_sha256=sha)
        entries.append({"file": index.name, "graph_sha256": sha})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "graphs": entries}), encoding="utf-8")
    sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    r = search_graphs(manifest, "page", manifest_sha256=sha, source_db=db, limit=20)
    data = r["data"]
    assert len(data["graphs"]) == 2 and all(g["source_state"] == "matched" for g in data["graphs"])
    assert data["candidate_nodes"] == sum(g["node_count"] for g in data["graphs"])
    pairs = [(h["graph_sha256"], h["node"]["id"]) for h in data["hits"]]
    assert len(pairs) == len(set(pairs))
    assert {g for g, _ in pairs} == {e["graph_sha256"] for e in entries}
    assert len({node for _, node in pairs}) < len(pairs)
    assert r["meta"]["request_count"] == 0
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    manifest.write_text(json.dumps({"version": 1, "graphs": entries[::-1]}), encoding="utf-8")
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        search_graphs(manifest, "page", manifest_sha256=sha)
    sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    result = CliRunner().invoke(
        app,
        [
            "report",
            "knowledge-multi-search",
            "--manifest",
            str(manifest),
            "--manifest-sha256",
            sha,
            "--query",
            "page",
            "--limit",
            "20",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["hits"] == data["hits"]
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.multi_graph.MAX_TOTAL_INDEX_BYTES", 1)
        with pytest.raises(SeoError, match="byte budget"):
            search_graphs(manifest, "page", manifest_sha256=sha)
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.multi_graph.MAX_TOTAL_NODES", 1)
        with pytest.raises(SeoError, match="node budget"):
            search_graphs(manifest, "page", manifest_sha256=sha)
    limited = search_graphs(manifest, "page", manifest_sha256=sha, limit=1, strict=True)
    assert envelope_exit_code(limited) == 5
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
    with pytest.raises(SeoError, match="source changed"):
        search_graphs(manifest, "page", manifest_sha256=sha, source_db=db)


@pytest.mark.parametrize("filename", ["../a.sqlite3", "a/b.sqlite3", "a:stream.sqlite3", "a.db"])
def test_multi_graph_rejects_nonlocal_names(tmp_path, filename):
    import hashlib

    from lv24_seo.analysis.multi_graph import search_graphs

    manifest = tmp_path / "manifest.json"
    raw = json.dumps(
        {
            "version": 1,
            "graphs": [
                {"file": filename, "graph_sha256": "a" * 64},
                {"file": "b.sqlite3", "graph_sha256": "b" * 64},
            ],
        }
    ).encode()
    manifest.write_bytes(raw)
    with pytest.raises(SeoError, match="artifact name"):
        search_graphs(manifest, "page", manifest_sha256=hashlib.sha256(raw).hexdigest())


def test_multi_graph_duplicate_digest_rejected(tmp_path):
    import hashlib

    from lv24_seo.analysis.multi_graph import search_graphs

    manifest = tmp_path / "manifest.json"
    raw = json.dumps(
        {
            "version": 1,
            "graphs": [
                {"file": "a.sqlite3", "graph_sha256": "a" * 64},
                {"file": "b.sqlite3", "graph_sha256": "a" * 64},
            ],
        }
    ).encode()
    manifest.write_bytes(raw)
    with pytest.raises(SeoError, match="duplicate graph"):
        search_graphs(manifest, "page", manifest_sha256=hashlib.sha256(raw).hexdigest())


def large_graph_fixture(tmp_path, *, extras=44):
    """Generate an actual graph from two synthetic crawls and local triage records."""
    urls = [A, *[SITE + f"/product-{i:02}" for i in range(1, 30)]]
    collector = FindingCollector(A, user_agent="test", respect_robots=True)
    pages = []
    headers = {"Content-Type": "text/html; charset=utf-8"}
    for url in urls:
        body = (
            f'<html><head><link rel="canonical" href="{A}">'
            '<meta name="robots" content="noindex"></head><body></body></html>'
        ).encode()
        page = parse_html(url, body, status=200, final_url=url, headers=headers)
        collector.capture(page, FetchResult(url, 200, url, headers=headers, body=body))
        pages.append(page)
    ctx = RuleContext(pages=pages, site_url=SITE)
    ev, _ = collector.finish(
        pages, [*NOINDEX.run(ctx), *CANONICAL.run(ctx)], crawl_incomplete=False
    )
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
                        "finding_observations": ev,
                    },
                )
            )
        for i, url in enumerate(urls):
            for j, rule in enumerate(("canonical-mismatch", RULE)):
                store.upsert_issue(rule, "high", "property", url, seen_at=DAY)
                store.upsert_task("crawl", "property", url, rule, seen_at=DAY)
                if i * 2 + j < extras:
                    store.upsert_task("review", "property", url, rule, seen_at=DAY)
    return db, ids


def test_large_persistent_vector_graph_explicit_bound(tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index, search_knowledge_index
    from lv24_seo.analysis.knowledge_vectors import build_vectors

    db, ids = large_graph_fixture(tmp_path)
    index = tmp_path / "knowledge.sqlite3"
    cache = tmp_path / "vectors.json"
    initial = build_knowledge_index(db, *ids, A, index=index)["data"]
    assert initial["node_count"] == 256
    sha = initial["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    before = db.read_bytes(), index.read_bytes()
    calls = []

    def encoder(inputs, model, port):
        calls.append(len(inputs))
        return [[1.0, 0.0] if "noindex" in text else [0.0, 1.0] for text in inputs], 1, 2

    monkeypatch.setattr("lv24_seo.analysis.knowledge_vectors._encode_inputs", encoder)
    opts = {"graph_sha256": sha, "model": "mock"}
    with pytest.raises(SeoError, match=r"1\.\.64 nodes"):
        build_vectors(index, cache, **opts, allow_write=True)
    assert not calls and not cache.exists()
    with pytest.raises(SeoError, match=r"1\.\.64 nodes"):
        search_knowledge_index(index, "noindex", expected_sha256=sha, model="mock")
    r = build_vectors(index, cache, **opts, max_nodes=256)
    assert r["data"]["node_count"] == r["data"]["max_nodes"] == 256
    assert not calls and not cache.exists()
    p = build_vectors(index, cache, **opts, max_nodes=256, allow_write=True)
    cs = p["data"]["vector_sha256"]
    raw = cache.read_bytes()
    for hybrid in (False, True):
        found = search_knowledge_index(
            index,
            "noindex",
            expected_sha256=sha,
            model="mock",
            vector_cache=cache,
            vector_sha256=cs,
            source_db=db,
            hybrid=hybrid,
            limit=5,
        )
        assert found["data"]["source_state"] == "matched"
        assert found["meta"]["total"] == 256
        assert found["data"]["compatibility_probe"] == "passed"
        assert len(found["data"]["hits"]) == 5
    assert calls == [256, 2, 2]
    assert before == (db.read_bytes(), index.read_bytes()) and cache.read_bytes() == raw


def test_vector_scale_rejects_over_limit_and_cli_preview(tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_index import build_knowledge_index
    from lv24_seo.analysis.knowledge_vectors import build_vectors

    db, ids = large_graph_fixture(tmp_path, extras=45)
    index = tmp_path / "knowledge.sqlite3"
    cache = tmp_path / "vectors.json"
    p = build_knowledge_index(db, *ids, A, index=index)["data"]
    assert p["node_count"] == 257
    sha = p["graph_sha256"]
    build_knowledge_index(db, *ids, A, index=index, allow_write=True, expected_sha256=sha)
    monkeypatch.setattr(
        "lv24_seo.analysis.knowledge_vectors._encode_inputs",
        lambda *args: pytest.fail("unexpected encoding"),
    )
    for limit in (False, 0, 257):
        with pytest.raises(SeoError, match="max nodes"):
            build_vectors(index, cache, graph_sha256=sha, model="mock", max_nodes=limit)
    with pytest.raises(SeoError, match=r"1\.\.256 nodes"):
        build_vectors(index, cache, graph_sha256=sha, model="mock", max_nodes=256, allow_write=True)
    result = CliRunner().invoke(
        app,
        [
            "report",
            "knowledge-vectors",
            "--index",
            str(index),
            "--output",
            str(cache),
            "--graph-sha256",
            sha,
            "--local-embedding-model",
            "mock",
            "--max-nodes",
            "256",
            "--json",
        ],
    )
    assert result.exit_code == 2 and not cache.exists()


@pytest.mark.parametrize("provider", ["local", "openai", "groq", "mistral"])
@pytest.mark.parametrize(
    "mode", ["agree", "partial", "disagree", "stale", "redirect", "wrong_model"]
)
def test_agent_consensus_transport_and_refusal(tmp_path, monkeypatch, provider, mode):
    import httpx

    from lv24_seo.analysis.agent_review import review_agents
    from lv24_seo.analysis.local_review import ReviewAdapter

    db, ids, issue, _ = fixture(tmp_path, receipt=False)
    before = db.read_bytes()
    monkeypatch.setenv("LV24_SEO_OPENAI_API_KEY", "synthetic-openai")
    monkeypatch.setenv("LV24_SEO_GROQ_API_KEY", "synthetic-groq")
    monkeypatch.setenv("LV24_SEO_MISTRAL_API_KEY", "synthetic-mistral")
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        is_second = body["model"] == "reviewer"
        assert set(body["messages"][1]) == {"role", "content"}
        assert all(set(x) == {"number", "kind"} for x in json.loads(body["messages"][1]["content"]))
        assert A not in req.content.decode() and "private_payload" not in req.content.decode()
        assert body["response_format"] == {"type": "json_object"}
        if is_second and provider != "local":
            endpoint = {
                "openai": "https://api.openai.com/v1/chat/completions",
                "groq": "https://api.groq.com/openai/v1/chat/completions",
                "mistral": "https://api.mistral.ai/v1/chat/completions",
            }[provider]
            assert str(req.url) == endpoint
            assert req.headers["authorization"] == "Bearer synthetic-" + provider
            if provider == "mistral":
                assert body["max_tokens"] == 256 and "max_completion_tokens" not in body
            else:
                assert body["max_completion_tokens"] == 256 and "max_tokens" not in body
            assert (body.get("store") is False) == (provider == "openai")
        else:
            assert str(req.url) == "http://127.0.0.1:1234/v1/chat/completions"
            assert "authorization" not in req.headers and body["max_tokens"] == 256
        if mode == "stale" and not is_second:
            with Store(db) as store:
                store.set_issue_state(issue, "ignored")
        if mode == "redirect" and is_second:
            return httpx.Response(302, headers={"Location": "https://example.com/secret"})
        indices = [1]
        if mode == "partial" and not is_second:
            indices = [1, 2]
        if mode == "disagree" and is_second:
            indices = [2]
        data = {
            "model": "wrong" if mode == "wrong_model" and is_second else body["model"],
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps({"selection": indices})},
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        ),
    )
    args = {
        "planner": ReviewAdapter("local", "planner"),
        "reviewer": ReviewAdapter(provider, "reviewer"),
        "allow_cloud": provider != "local",
        "strict": True,
    }
    if mode in {"stale", "redirect", "wrong_model"}:
        with pytest.raises(SeoError) as exc:
            review_agents(db, *ids, A, **args)
        assert "synthetic-" not in str(exc.value)
        assert len(calls) == (1 if mode == "stale" else 2)
        accounting = exc.value.detail["review_attempts"]
        assert accounting == {
            "model_http_attempts_started": len(calls),
            "cloud_http_attempts_started": int(provider != "local" and mode != "stale"),
            "validated_model_responses": 1,
            "cloud_billing_possible": provider != "local" and mode != "stale",
            "all_started_responses_validated": mode == "stale",
            "validated_reported_usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
            },
        }
        assert "synthetic-" not in json.dumps(exc.value.to_dict())
    else:
        p = review_agents(db, *ids, A, **args)
        data = p["data"]
        info = data["agent_review"]
        assert (
            info["status"]
            == {"agree": "validated", "partial": "partial_consensus", "disagree": "no_consensus"}[
                mode
            ]
        )
        assert info["cloud_model_calls"] == int(provider != "local")
        assert info["total_usage"]["total_tokens"] == 220
        assert data["budget"] == {
            "max_actions": 10,
            "model_calls": 2,
            "external_tool_calls": 0,
            "writes": 0,
        }
        assert data["execution_authorized"] is False
        assert envelope_exit_code(p) == (0 if mode == "agree" else 5)
        assert data["proposal_validated"] == (mode != "disagree")
        assert (len(data["selected_actions"] or [])) == int(mode != "disagree")
        assert len(calls) == 2 and calls[0]["messages"] == calls[1]["messages"]
    if mode != "stale":
        assert db.read_bytes() == before


def test_agent_review_consent_and_preflight(tmp_path, monkeypatch):
    from lv24_seo.analysis.agent_review import review_agents
    from lv24_seo.analysis.local_review import ReviewAdapter

    db, ids, _, _ = fixture(tmp_path, receipt=False)
    monkeypatch.delenv("LV24_SEO_GROQ_API_KEY", raising=False)
    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client", lambda: pytest.fail("unexpected network call")
    )
    local = ReviewAdapter("local", "planner")
    cloud = ReviewAdapter("groq", "reviewer")
    mistral = ReviewAdapter("mistral", "reviewer")
    monkeypatch.delenv("LV24_SEO_MISTRAL_API_KEY", raising=False)
    with pytest.raises(SeoError, match="explicit consent"):
        review_agents(db, *ids, A, planner=local, reviewer=mistral)
    with pytest.raises(SeoError, match="LV24_SEO_MISTRAL_API_KEY"):
        review_agents(db, *ids, A, planner=local, reviewer=mistral, allow_cloud=True)
    with pytest.raises(SeoError, match="explicit consent"):
        review_agents(db, *ids, A, planner=local, reviewer=cloud)
    with pytest.raises(SeoError, match="LV24_SEO_GROQ_API_KEY"):
        review_agents(db, *ids, A, planner=local, reviewer=cloud, allow_cloud=True)
    with pytest.raises(SeoError, match="distinct"):
        review_agents(db, *ids, A, planner=local, reviewer=local)
    with pytest.raises(SeoError, match="unknown review provider"):
        review_agents(
            db, *ids, A, planner=ReviewAdapter("https://example.com", "x"), allow_cloud=True
        )
    with pytest.raises(SeoError, match="cloud port"):
        review_agents(db, *ids, A, planner=ReviewAdapter("groq", "x", 9999), allow_cloud=True)
    p = review_agents(
        db, *ids, A, planner=local, reviewer=cloud, allow_cloud=True, max_actions=1, strict=True
    )
    assert p["data"]["agent_review"]["status"] == "skipped_strict_incomplete"
    assert p["data"]["budget"]["model_calls"] == 0
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    args = [
        "report",
        "agent-review",
        "--previous-run",
        str(ids[0]),
        "--current-run",
        str(ids[1]),
        "--url",
        A,
        "--config",
        str(cfg),
        "--planner",
        "planner",
        "--json",
    ]
    result = CliRunner().invoke(app, [*args, "--reviewer-provider", "groq"])
    assert result.exit_code == 2, result.output
    result = CliRunner().invoke(
        app, [*args, "--reviewer", "reviewer", "--reviewer-provider", "groq"]
    )
    assert result.exit_code != 0 and "explicit consent" in result.stdout
