"""Failure accounting is a local observation, not a provider billing receipt."""

import json

import httpx
import pytest
from test_evidence_graph import A, fixture
from typer.testing import CliRunner

from lv24_seo.analysis.action_plan import build_action_plan
from lv24_seo.cli.main import app
from lv24_seo.store import Store


@pytest.mark.parametrize("mode", ["missing_second_key", "first_timeout", "second_error", "stale"])
def test_cloud_failure_receipt_bound_cli(tmp_path, monkeypatch, mode):
    db, ids, issue, _ = fixture(tmp_path, receipt=False)
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    data = build_action_plan(db, *ids, A, include_context=True)["data"]
    before = db.read_bytes()
    monkeypatch.setenv("LV24_SEO_OPENAI_API_KEY", "synthetic-first-key")
    monkeypatch.setenv("LV24_SEO_GROQ_API_KEY", "synthetic-second-key")
    if mode == "missing_second_key":
        monkeypatch.delenv("LV24_SEO_GROQ_API_KEY")
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(str(req.url))
        assert "example.com" not in req.content.decode()
        assert "synthetic-" not in req.content.decode()
        if mode == "first_timeout":
            raise httpx.ReadTimeout("synthetic-first-key", request=req)
        if mode == "second_error" and len(calls) == 2:
            return httpx.Response(503, content=b"synthetic-second-key")
        if mode == "stale":
            with Store(db) as store:
                store.set_issue_state(issue, "ignored")
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                json.dumps(
                    {
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": '{"selection":[1]}',
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
                    }
                ).encode()
            ),
        )

    monkeypatch.setattr(
        "lv24_seo.analysis.local_review._client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        ),
    )
    result = CliRunner().invoke(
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
            "--planner-provider",
            "openai",
            "--reviewer",
            "reviewer",
            "--reviewer-provider",
            "groq",
            "--allow-cloud-review",
            "--expected-graph-sha256",
            data["graph_sha256"],
            "--expected-catalogue-sha256",
            data["catalogue_sha256"],
            "--evidence-context",
            "--require-top-tier",
            "--strict",
            "--json",
        ],
    )
    started, validated, exit_code = {
        "missing_second_key": (0, 0, 3),
        "first_timeout": (1, 0, 4),
        "second_error": (2, 1, 4),
        "stale": (1, 1, 2),
    }[mode]
    assert result.exit_code == exit_code, result.output
    envelope = json.loads(result.stdout)
    assert not envelope["ok"] and "data" not in envelope
    assert "synthetic-" not in result.stdout
    assert envelope["error"]["detail"]["review_attempts"] == {
        "model_http_attempts_started": started,
        "cloud_http_attempts_started": started,
        "validated_model_responses": validated,
        "cloud_billing_possible": started > 0,
        "all_started_responses_validated": started == validated,
        "validated_reported_usage": {
            "prompt_tokens": 30 * validated,
            "completion_tokens": 5 * validated,
            "total_tokens": 35 * validated,
        },
    }
    assert (
        calls
        == [
            "https://api.openai.com/v1/chat/completions",
            "https://api.groq.com/openai/v1/chat/completions",
        ][:started]
    )
    if mode != "stale":
        assert db.read_bytes() == before
