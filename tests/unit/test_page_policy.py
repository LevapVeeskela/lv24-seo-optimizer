"""Technical evidence tests are synthetic and never contact a site."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.finding_lifecycle import compare_finding_runs
from lv24_seo.analysis.page_policy import FindingCollector, encoded, load_policy
from lv24_seo.cli.main import app
from lv24_seo.composition import DB_FILENAME
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import FetchResult, Issue, RuleContext
from lv24_seo.crawl.rules.rule_canonical_mismatch import RULE as CANONICAL
from lv24_seo.crawl.rules.rule_noindex_on_200 import RULE as NOINDEX
from lv24_seo.store import Store

SITE = "https://example.com"
URL = SITE + "/a"
TARGET = SITE + "/b"
HTML = b'<html><head><link rel="canonical" href="/a"></head><body></body></html>'
NOINDEX_HTML = HTML.replace(b"</head>", b'<meta name="robots" content="noindex"></head>')


def policy(*, expected="noindex", behavior="target", target=TARGET, url=URL):
    return load_policy(
        encoded(
            {
                "version": 1,
                "origin": SITE,
                "pages": [
                    {
                        "url": url,
                        "expected_indexability": expected,
                        "canonical_behavior": behavior,
                        "canonical_target": target,
                    }
                ],
            }
        )
    )


def collect(
    body=HTML,
    *,
    headers=None,
    status=200,
    final_url=URL,
    policies=None,
    incomplete=False,
    missing=False,
    user_agent="test-agent",
):
    collector = FindingCollector(URL, policies, user_agent=user_agent, respect_robots=True)
    if missing:
        return collector.finish([], [], crawl_incomplete=incomplete)
    headers = {"Content-Type": "text/html; charset=utf-8"} if headers is None else headers
    page = parse_html(URL, body, status=status, final_url=final_url, headers=headers)
    result = FetchResult(URL, status, final_url, headers=headers, body=body)
    ctx = RuleContext(pages=[page], site_url=SITE)
    issues = [*NOINDEX.run(ctx), *CANONICAL.run(ctx)]
    collector.capture(page, result)
    return collector.finish([page], issues, crawl_incomplete=incomplete)


def test_policy_mismatch_is_not_suppressed():
    ev, issues = collect(NOINDEX_HTML, policies=policy(expected="indexable"))
    row = ev["rows"][0]
    assert row["observations"] == {"canonical-mismatch": "pass", "noindex-on-200": "fail"}
    assert row["policy_checks"] == {"indexability": "violation", "canonical": "violation"}
    assert {i.rule_id for i in issues} == {"noindex-on-200"}
    assert ev["scope_complete"] is True


def test_policy_unknown_and_unvisited():
    ev, issues = collect(policies=policy(), missing=True, incomplete=True)
    row = ev["rows"][0]
    assert not issues
    assert row["snapshot_sha256"] is None
    assert row["policy_checks"] == {"indexability": "unknown", "canonical": "unknown"}
    assert set(row["observations"].values()) == {"not_evaluated"}
    assert not ev["scope_complete"]


@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "text/html", "X-Robots-Tag": "googlebot: noindex"},
        {"Content-Type": "text/html", "X-Robots-Tag": "index, noindex"},
        {"Content-Type": "text/html; charset=windows-1251"},
        {"Content-Type": "application/json"},
        {},
    ],
)
def test_ambiguous_headers_never_prove_noindex_pass_or_suppression(headers):
    ev, _ = collect(NOINDEX_HTML, headers=headers, policies=policy())
    row = ev["rows"][0]
    assert row["observations"]["noindex-on-200"] == "not_evaluated"
    assert row["policy_checks"]["indexability"] == "unknown"
    assert not ev["scope_complete"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": 404},
        {"final_url": TARGET},
        {"body": b"<html><head>"},
        {"body": HTML.replace(b'<link rel="canonical" href="/a">', b"")},
    ],
)
def test_unapplicable_canonical_is_not_pass(kwargs):
    ev, _ = collect(**kwargs)
    assert ev["rows"][0]["observations"]["canonical-mismatch"] == "not_evaluated"
    assert not ev["scope_complete"]


def test_duplicate_identity_never_suppresses():
    collector = FindingCollector(URL, policy(), user_agent="test", respect_robots=True)
    page = parse_html(URL, NOINDEX_HTML, headers={"Content-Type": "text/html"})
    result = FetchResult(URL, 200, URL, headers=page.headers, body=NOINDEX_HTML)
    collector.capture(page, result)
    collector.capture(page, result)
    issue = Issue("noindex-on-200", "critical", URL)
    ev, kept = collector.finish([page, page], [issue], crawl_incomplete=False)
    assert kept == [issue]
    assert ev["rows"][0]["observations"]["noindex-on-200"] == "not_evaluated"
    assert not ev["scope_complete"]


def test_policy_validation_and_fingerprint():
    assert policy().sha256 == policy().sha256
    assert policy(expected="indexable").sha256 != policy().sha256
    for kwargs in (
        {"url": URL + "#fragment"},
        {"url": "https://other.example/a"},
        {"target": URL},
        {"behavior": "self"},
        {"expected": "maybe"},
    ):
        with pytest.raises(SeoError):
            policy(**kwargs)
    with pytest.raises(SeoError):
        load_policy(b'{"version":1,"version":1}')


def record(store, evidence, when):
    return store.record_run(
        "crawl",
        "property",
        "ok",
        started_at=when,
        finished_at=when + timedelta(seconds=1),
        stats={"truncated": False, "errors": 0, "blocked": 0, "finding_observations": evidence},
    )


def test_stored_run_cli_is_read_only_and_preserves_suppression(tmp_path):
    db = tmp_path / DB_FILENAME
    cfg = tmp_path / "seo.toml"
    cfg.write_text('[storage]\ndata_dir = "."\n', encoding="utf-8")
    when = datetime(2026, 12, 1, tzinfo=UTC)
    intentional = NOINDEX_HTML.replace(b'href="/a"', b'href="/b"')
    ev, kept = collect(intentional, policies=policy())
    assert kept == []
    with Store(db) as store:
        a = record(store, ev, when)
        b = record(store, ev, when + timedelta(seconds=2))
    before = db.read_bytes()
    result = CliRunner().invoke(
        app,
        [
            "report",
            "finding-lifecycle",
            "--previous-run",
            str(a),
            "--current-run",
            str(b),
            "--config",
            str(cfg),
            "--strict",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    p = json.loads(result.stdout)
    assert p["data"]["counts"]["suppressed"] == 2
    assert p["data"]["previous_run"]["id"] == a
    assert db.read_bytes() == before


def test_missing_prior_and_crawl_settings_mismatch(tmp_path):
    db = tmp_path / DB_FILENAME
    when = datetime(2026, 12, 1, tzinfo=UTC)
    absent, _ = collect(missing=True, incomplete=True)
    fail, _ = collect(NOINDEX_HTML)
    changed, _ = collect(NOINDEX_HTML, user_agent="different")
    with Store(db) as store:
        a = record(store, absent, when)
        b = record(store, fail, when + timedelta(seconds=2))
        c = record(store, changed, when + timedelta(seconds=4))
        legacy = store.record_run("crawl", "property", "ok")
    p = compare_finding_runs(db, a, b, strict=True)
    assert p["data"]["counts"]["detected"] == 1
    assert envelope_exit_code(p) == 5
    with pytest.raises(SeoError, match="same scope and policy"):
        compare_finding_runs(db, b, c)
    with pytest.raises(SeoError, match=r"no explicit|missing"):
        compare_finding_runs(db, c, legacy)
    with pytest.raises(SeoError, match="increasing"):
        compare_finding_runs(db, b, a)
