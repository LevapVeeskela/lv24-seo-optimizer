"""Closed context and model abstention contracts."""

import json

import httpx
import pytest
from test_evidence_graph import RULE, A, fixture
from typer.testing import CliRunner

from lv24_seo.analysis.action_plan import build_action_plan
from lv24_seo.analysis.agent_review import review_agents
from lv24_seo.analysis.local_review import ReviewAdapter, _select
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store


@pytest.mark.parametrize("selections", [([1], [1]), ([1], []), ([], []), ([1, 2], [1]), ([2], [2])])
def test_context_review_and_abstention(tmp_path, monkeypatch, selections):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    with Store(db) as store:
        store.upsert_task(
            "untrusted-instruction", "property", A, RULE, payload={"private_payload": "secret text"}
        )
    base = build_action_plan(db, *ids, A)["data"]
    assert "review_context" not in base
    enriched = build_action_plan(db, *ids, A, include_context=True)["data"]
    rows = enriched["review_context"]
    assert enriched["review_context_sha256"] == fingerprint(rows)
    assert base["catalogue_sha256"] == enriched["catalogue_sha256"]
    assert rows[0]["after"] == "fail" and rows[0]["rule"] == "canonical-mismatch"
    assert rows[1]["before"] == "fail" and rows[1]["after"] == "pass"
    assert rows[1]["issue_state"] == "open" and rows[1]["distance"] == 0
    assert rows[1]["task_counts"]["in_progress"] == rows[1]["task_counts"]["open"] == 1
    calls = []

    def handler(req):
        body = json.loads(req.content)
        assert req.headers.get("authorization") is None
        assert body["response_format"]["type"] == "json_schema"
        schema = body["response_format"]["json_schema"]["schema"]
        assert schema["required"] == ["selection"] and schema["additionalProperties"] is False
        assert schema["properties"]["selection"]["maxItems"] == 2
        index = len(calls)
        calls.append(body["messages"])
        assert "example.com" not in req.content.decode()
        assert "private_payload" not in req.content.decode()
        assert "untrusted-instruction" not in req.content.decode()
        assert "secret text" not in req.content.decode()
        assert json.loads(body["messages"][1]["content"]) == [
            {"number": i + 1, "kind": a["kind"], **row}
            for i, (a, row) in enumerate(zip(base["candidates"], rows, strict=True))
        ]
        data = {
            "model": body["model"],
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"selection": selections[index]}),
                    },
                }
            ],
            "usage": {"prompt_tokens": 250, "completion_tokens": 10, "total_tokens": 260},
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        ),
    )
    before = db.read_bytes()
    p = review_agents(
        db,
        *ids,
        A,
        planner=ReviewAdapter("local", "planner"),
        reviewer=ReviewAdapter("local", "reviewer"),
        evidence_context=True,
        expected_graph_sha256=base["graph_sha256"],
        expected_catalogue_sha256=base["catalogue_sha256"],
        strict=True,
    )
    data = p["data"]
    assert data["agent_review"]["profile"] == "typed_evidence_consensus_v1"
    assert len(calls) == 2 and calls[0][0] != calls[1][0] and calls[0][1] == calls[1][1]
    assert data["agent_review"]["total_usage"]["total_tokens"] == 520
    common = set(selections[0]) & set(selections[1])
    assert len(data["selected_actions"] or []) == len(common)
    assert data["execution_authorized"] is False
    assert data["proposal_validated"] == bool(common)
    gap = selections == ([2], [2])
    if gap:
        assert data["agent_review"]["status"] == "priority_gap"
        assert data["agent_review"]["priority_gap_action_ids"] == [base["candidates"][0]["id"]]
    else:
        assert not data["agent_review"]["priority_gap_action_ids"]
    assert envelope_exit_code(p) == (0 if selections == ([1], [1]) else 5)
    assert data["review_context_sha256"] == enriched["review_context_sha256"]
    assert db.read_bytes() == before


def test_context_rejects_untyped_payload_before_network(tmp_path, monkeypatch):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    data = build_action_plan(db, *ids, A, include_context=True)["data"]
    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client", lambda: pytest.fail("unexpected network call")
    )
    for patch in (
        {"rule": "arbitrary prompt"},
        {"distance": True},
        {"extra": "URL"},
        {"task_counts": {"open": 9}},
        {"evidence_count": -1},
    ):
        rows = [dict(row) for row in data["review_context"]]
        rows[0].update(patch)
        with pytest.raises(SeoError, match="closed-schema"):
            _select("planner", 1234, data["candidates"], context=rows)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    cli = CliRunner().invoke(
        app,
        [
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
            "--evidence-context",
            "--max-actions",
            "1",
            "--strict",
            "--json",
        ],
    )
    assert cli.exit_code == 5, cli.output
    assert json.loads(cli.stdout)["data"]["agent_review"]["status"] == "skipped_strict_incomplete"


def test_expected_snapshot_preflight_no_model_on_stale(tmp_path, monkeypatch):
    db, ids, issue, _ = fixture(tmp_path, receipt=False)
    data = build_action_plan(db, *ids, A)["data"]
    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client", lambda: pytest.fail("unexpected model call")
    )
    args = {
        "planner": ReviewAdapter("local", "planner"),
        "reviewer": ReviewAdapter("local", "reviewer"),
        "evidence_context": True,
    }
    bound = {
        "expected_graph_sha256": data["graph_sha256"],
        "expected_catalogue_sha256": data["catalogue_sha256"],
    }
    for kwargs in (
        {"expected_graph_sha256": data["graph_sha256"]},
        {"expected_graph_sha256": "bad", "expected_catalogue_sha256": "0" * 64},
    ):
        with pytest.raises(SeoError, match="both exact"):
            review_agents(db, *ids, A, **args, **kwargs)
    with pytest.raises(SeoError, match="stale expected"):
        review_agents(db, *ids, A, **args, **{**bound, "expected_catalogue_sha256": "0" * 64})
    with Store(db) as store:
        store.set_issue_state(issue, "ignored")
    with pytest.raises(SeoError, match="stale expected"):
        review_agents(db, *ids, A, **args, **bound)


def test_bound_cli_skips_incomplete_without_model(tmp_path, monkeypatch):
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    data = build_action_plan(db, *ids, A, max_actions=1)["data"]
    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client", lambda: pytest.fail("unexpected model call")
    )
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n')
    argv = [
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
        "--reviewer",
        "reviewer",
        "--evidence-context",
        "--max-actions",
        "1",
        "--strict",
        "--json",
        "--expected-graph-sha256",
        data["graph_sha256"],
        "--expected-catalogue-sha256",
        data["catalogue_sha256"],
    ]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 5, result.output
    assert (
        json.loads(result.stdout)["data"]["agent_review"]["status"] == "skipped_strict_incomplete"
    )
