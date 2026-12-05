"""Offline JSON-LD regression evidence, not provider eligibility."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.schema_regression import MAX_BLOCKS, MAX_NODES, compare_schema
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError


def doc(*blocks, extra=""):
    scripts = "".join(
        '<script type="application/ld+json">' + block + "</script>" for block in blocks
    )
    return f"<html><head>{scripts}</head><body>{extra}</body></html>".encode()


def payload(value):
    return json.dumps(value)


def changes(result):
    return {row["type"]: row for row in result["data"]["changes"]}


def article():
    return {
        "@type": "Article",
        "headline": "Example",
        "datePublished": "2026-01-01",
        "author": {"name": "Author"},
        "image": "https://example.com/image.jpg",
    }


def test_declared_loss_and_new_incomplete():
    item = article()
    old = doc(payload({"@graph": [item, {"@type": "Organization", "name": "Example"}]}))
    item.pop("image")
    new = doc(payload(item))
    result = compare_schema(old, new)
    assert result["data"]["blocking_types"] == ["Article", "Organization"]
    assert result["meta"]["gate_exit_code"] == 6
    rows = changes(result)
    assert rows["Article"]["incomplete_increased"] is True
    assert rows["Organization"]["declaration_loss"] is True
    assert rows["Organization"]["field_check_applicable"] is False
    assert result["data"]["baseline"]["sha256"] == hashlib.sha256(old).hexdigest()


def test_multitype_and_unordered_graph():
    item = article()
    item["@type"] = ["Article", "Product", "Article"]
    item["name"] = "Example"
    item["offers"] = {"price": 1}
    other = {"@type": "Event", "name": "Event", "startDate": "2026-01-01"}
    result = compare_schema(doc(payload([item, other])), doc(payload({"@graph": [other, item]})))
    assert result["data"]["state"] == "passed"
    assert changes(result)["Article"]["baseline_declared"] == 1
    assert changes(result)["Product"]["baseline_incomplete"] == 0
    assert changes(result)["Event"]["baseline_incomplete"] == 1


def test_removing_all_blocks_and_new_blocks():
    old, empty = doc(payload(article())), doc()
    assert compare_schema(old, empty)["data"]["blocking_types"] == ["Article"]
    assert compare_schema(empty, old)["data"]["state"] == "passed"


@pytest.mark.parametrize(
    "block",
    [
        "",
        "{broken",
        '{"@type":"Article","@type":"Event"}',
        '{"@type":"Article","value":NaN}',
        '{"@graph":{}}',
        '{"@type":["Article",null]}',
        "null",
        "[1]",
    ],
)
def test_bad_json_unknown(block):
    result = compare_schema(doc(payload(article())), doc(block))
    assert result["data"]["state"] == "unknown"
    assert result["data"]["changes"] is None
    assert result["meta"]["gate_exit_code"] == 5


def test_limits_and_incomplete_document():
    for candidate in (
        doc(*(["{}"] * (MAX_BLOCKS + 1))),
        doc(payload([{}] * (MAX_NODES + 1))),
        b"<html><head></head><body>",
        doc(extra='<script type="application/ld+json" src="x"></script>'),
    ):
        assert compare_schema(doc(), candidate)["meta"]["gate_exit_code"] == 5
    with pytest.raises(SeoError):
        compare_schema(doc(), b"\xff")


def test_inactive_and_nested_not_invented():
    candidate = doc(
        payload({"@type": "Unlisted", "nested": article()}),
        extra='<template><script type="application/ld+json">broken</script></template>',
    )
    result = compare_schema(doc(), candidate)
    assert result["data"]["state"] == "passed"
    assert changes(result)["Article"]["candidate_declared"] == 0


def test_cli_exit_and_no_raw_source(tmp_path):
    old, new = tmp_path / "old.html", tmp_path / "new.html"
    old.write_bytes(doc(payload(article())))
    runner = CliRunner()
    args = ["geo", "schema-regression", "--baseline", str(old), "--candidate", str(new), "--json"]
    for raw, code, state in (
        (doc(payload(article())), 0, "passed"),
        (doc(), 6, "failed"),
        (doc("{broken"), 5, "unknown"),
    ):
        new.write_bytes(raw)
        result = runner.invoke(app, args)
        assert result.exit_code == code, result.stdout
        assert json.loads(result.stdout)["data"]["state"] == state
        assert "https://example.com/image.jpg" not in result.stdout
