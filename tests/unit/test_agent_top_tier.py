"""Top-tier coverage is an opt-in review-only guard, not a new decision authority."""

from unittest.mock import Mock

import pytest
from test_evidence_graph import CANONICAL, NOINDEX, SITE, A, B, C, fixture

from lv24_seo.analysis import agent_review as ar
from lv24_seo.analysis.action_plan import build_action_plan
from lv24_seo.analysis.local_review import ReviewAdapter
from lv24_seo.analysis.page_policy import FindingCollector
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import FetchResult, RuleContext


def two_failures(*, previous, external=False, unlisted=False):
    collector = FindingCollector(A, user_agent="test", respect_robots=True)
    pages = []
    for url, target in ((A, B if previous else A), (B, B), (C, A)):
        robots = (
            '<meta name="robots" content="noindex">' if (url == A and previous) or url == C else ""
        )
        body = (
            f'<html><head><link rel="canonical" href="{target}">{robots}</head><body></body></html>'
        ).encode()
        headers = {"Content-Type": "text/html; charset=utf-8"}
        page = parse_html(url, body, status=200, final_url=url, headers=headers)
        collector.capture(page, FetchResult(url, 200, url, headers=headers, body=body))
        pages.append(page)
    ctx = RuleContext(pages=pages, site_url=SITE)
    return collector.finish(
        pages, [*NOINDEX.run(ctx), *CANONICAL.run(ctx)], crawl_incomplete=False
    )[0]


@pytest.mark.parametrize("selection,expected", [([1], 5), ([1, 2], 0), ([], 5), ([3], 5)])
def test_same_tier_and_abstention_coverage(tmp_path, monkeypatch, selection, expected):
    monkeypatch.setattr("test_evidence_graph.evidence", two_failures)
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    base = build_action_plan(db, *ids, A, include_context=True)["data"]
    assert [c["kind"] for c in base["candidates"]] == [
        "review_observed_failure",
        "review_observed_failure",
        "review_resolution_candidate",
    ]
    required = [c["id"] for c in base["candidates"][:2]]
    select = Mock(
        return_value=(selection, {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25})
    )
    monkeypatch.setattr(ar, "_select", select)
    before = db.read_bytes()
    kwargs = {
        "planner": ReviewAdapter("local", "planner"),
        "reviewer": ReviewAdapter("local", "reviewer"),
        "evidence_context": True,
        "strict": True,
    }
    old = ar.review_agents(db, *ids, A, **kwargs)
    assert "priority_coverage" not in old["data"]["agent_review"]
    if selection == [1]:
        assert envelope_exit_code(old) == 0
    checked = ar.review_agents(db, *ids, A, require_top_tier=True, **kwargs)
    data = checked["data"]
    review = data["agent_review"]
    assert review["profile"] == "typed_evidence_consensus_top_tier_v1"
    assert review["priority_coverage"]["required_action_ids"] == required
    assert review["priority_coverage"]["missing_action_ids"] == [
        v for i, v in enumerate(required, 1) if i not in selection
    ]
    assert review["priority_coverage"]["status"] == ("complete" if expected == 0 else "missing")
    assert envelope_exit_code(checked) == expected
    assert data["execution_authorized"] is False
    assert data["budget"]["writes"] == 0 and db.read_bytes() == before


def test_mode_requires_strict_typed_context_before_model(tmp_path, monkeypatch):
    select = Mock()
    monkeypatch.setattr(ar, "_select", select)
    for strict, context in [(False, True), (True, False), (False, False)]:
        with pytest.raises(SeoError, match="requires strict typed"):
            ar.review_agents(
                tmp_path / "missing.sqlite3",
                1,
                2,
                A,
                planner=ReviewAdapter("local", "planner"),
                require_top_tier=True,
                strict=strict,
                evidence_context=context,
            )
    select.assert_not_called()


def test_cli_top_tier_and_truncated_preflight(tmp_path, monkeypatch):
    import json

    from typer.testing import CliRunner

    from lv24_seo.cli.main import app

    monkeypatch.setattr("test_evidence_graph.evidence", two_failures)
    db, ids, _, _ = fixture(tmp_path, receipt=False)
    before = db.read_bytes()
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    select = Mock(
        return_value=([1], {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25})
    )
    monkeypatch.setattr(ar, "_select", select)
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
        "--reviewer",
        "reviewer",
        "--evidence-context",
        "--require-top-tier",
        "--strict",
        "--json",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 5, result.output
    r = json.loads(result.stdout)["data"]["agent_review"]
    assert r["status"] == "priority_gap"
    assert len(r["priority_gap_action_ids"]) == 1
    assert r["priority_coverage"]["missing_action_ids"] == r["priority_gap_action_ids"]
    assert select.call_count == 2
    skipped = CliRunner().invoke(app, [*args, "--max-actions", "1"])
    assert skipped.exit_code == 5, skipped.output
    r = json.loads(skipped.stdout)["data"]["agent_review"]
    assert r["status"] == "skipped_strict_incomplete"
    assert r["priority_coverage"] == {
        "status": "unavailable",
        "required_action_ids": None,
        "missing_action_ids": None,
    }
    assert select.call_count == 2 and db.read_bytes() == before
