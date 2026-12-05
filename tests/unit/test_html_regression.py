"""Offline regression gate: evidence, thresholds and fail-closed behavior."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.regression import MAX_BYTES, FailOn, compare_html, compare_html_files
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError


def document(
    *, title="<title>Example</title>", description='<meta name="description" content="Example">',
    body="<h1>Example</h1>",
):
    return (
        f"<!doctype html><html><head>{title}{description}</head>"
        f"<body>{body}</body></html>"
    ).encode()


def test_new_regression_and_existing_unchanged_findings():
    old = document(description="")
    new = document(description="", title="")
    result = compare_html(old, new)
    data = result["data"]
    assert data["state"] == "failed"
    assert data["blocking_rules"] == ["title-missing"]
    rows = {r["rule_id"]: r for r in data["changes"]}
    assert rows["title-missing"]["change"] == "new"
    assert rows["meta-description-missing"]["change"] == "unchanged"
    assert result["meta"]["gate_exit_code"] == 6
    assert data["baseline"]["sha256"] == hashlib.sha256(old).hexdigest()
    assert data["candidate"]["bytes"] == len(new)
    assert result["meta"]["request_count"] == 0


def test_increased_counts_and_reduced_counts():
    old = document(body='<h1>Example</h1><img src="a"><img src="b" alt="">')
    new = document(body='<h1>Example</h1><img src="a"><img src="b">')
    result = compare_html(old, new)
    rows = {r["rule_id"]: r for r in result["data"]["changes"]}
    assert rows["image-alt-missing"]["baseline_count"] == 1
    assert rows["image-alt-missing"]["candidate_count"] == 2
    assert rows["image-alt-missing"]["change"] == "increased"
    assert result["data"]["blocking_rules"] == ["image-alt-missing"]
    improved = compare_html(new, old)
    assert improved["data"]["state"] == "passed"
    assert improved["data"]["blocking_rules"] == []
    assert {r["rule_id"]: r for r in improved["data"]["changes"]}[
        "image-alt-missing"
    ]["change"] == "reduced"


def test_low_severity_threshold():
    old = document()
    new = document(body='<h1>Example</h1><img alt="" loading="lazy" fetchpriority="high">')
    assert compare_html(old, new)["meta"]["gate_exit_code"] == 0
    result = compare_html(old, new, fail_on=FailOn.LOW)
    assert result["data"]["blocking_rules"] == ["image-loading-conflict"]
    assert result["meta"]["gate_exit_code"] == 6
    assert compare_html(old, document(body=""), fail_on=FailOn.HIGH)["data"]["state"] == "passed"


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"<h1>Not a full document</h1>",
        b"<html><head></head><body><p>Unclosed</body></html>",
        b"<html><head></head><body></body>",
        b"<html><body></body><head></head></html>",
        b"<html><head></head><body/><body></body></html>",
        b"<html><head></head><body>" + b"<div>" * 129 + b"</div>" * 129 + b"</body></html>",
        b"<div><html><head></head><body></body></html></div>",
    ],
)
def test_incomplete_cannot_pass(bad):
    for old, new in ((bad, document()), (document(), bad)):
        result = compare_html(old, new)
        assert result["data"]["state"] == "unknown"
        assert result["data"]["changes"] is None
        assert result["data"]["blocking_rules"] is None
        assert result["meta"]["gate_exit_code"] == 5
        assert result["meta"]["truncated"] is True


def test_bounds_and_no_raw_text(tmp_path):
    old, new = tmp_path / "old.html", tmp_path / "new.html"
    raw = b"\xef\xbb\xbf" + document(body="<h1>Unique secret-like marker</h1>")
    old.write_bytes(raw)
    new.write_bytes(document())
    result = compare_html_files(old, new)
    assert result["data"]["baseline"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert "Unique secret-like marker" not in json.dumps(result)
    for invalid in (b"\xff", b"x" * (MAX_BYTES + 1)):
        new.write_bytes(invalid)
        with pytest.raises(SeoError):
            compare_html_files(old, new)
    with pytest.raises(SeoError):
        compare_html_files(old, tmp_path)


def test_cli_exit_codes_and_json(tmp_path):
    old, new = tmp_path / "old.html", tmp_path / "new.html"
    old.write_bytes(document())
    runner = CliRunner()
    args = [
        "geo", "regression", "--baseline", str(old), "--candidate", str(new), "--json"
    ]
    for body, code, state in (
        (document(), 0, "passed"),
        (document(title=""), 6, "failed"),
        (b"<p>Unclosed", 5, "unknown"),
    ):
        new.write_bytes(body)
        result = runner.invoke(app, args)
        assert result.exit_code == code, result.stdout
        assert json.loads(result.stdout)["data"]["state"] == state
    new.write_bytes(b"\xff")
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == "INVALID_INPUT"
