"""Canonical graph tests use literal HTML, not inferred search-engine selection."""

import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.canonical_graph import MAX_BYTES, MAX_DECLARATIONS, inspect_canonicals
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError

SITE = "https://example.com"


def html(*targets):
    links = "".join(f'<link rel="canonical" href="{target}">' for target in targets)
    return f"<html><head>{links}</head><body></body></html>"


def run(tmp_path, pages):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 1, "origin": SITE, "pages": pages}), encoding="utf-8")
    return CliRunner().invoke(
        app, ["geo", "canonicals", "--manifest", str(path), "--strict", "--json"]
    )


def page(path, body):
    return {"url": SITE + path, "html": body}


def test_chain_cycle_and_self(tmp_path):
    result = run(
        tmp_path,
        [
            page("/a", html("/b")),
            page("/b", html("/c")),
            page("/c", html("/c")),
            page("/d", html("/e")),
            page("/e", html("/d")),
            page("/f", html("/d")),
            page("/g", html()),
            page("/h", html("/g")),
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    rows = {r["url"]: r for r in data["pages"]}
    assert rows[SITE + "/a"]["terminal_state"] == "self"
    assert rows[SITE + "/a"]["hops"] == 2
    assert rows[SITE + "/c"]["declaration_state"] == "self"
    assert rows[SITE + "/d"]["terminal_state"] == "cycle"
    assert rows[SITE + "/f"]["terminal_state"] == "leads_to_cycle"
    assert rows[SITE + "/h"]["terminal_state"] == "no_declaration"
    assert data["cycles"] == [[SITE + "/d", SITE + "/e"]]
    assert data["site_wide_complete"] is False
    assert (
        result.stdout
        == run(
            tmp_path,
            [
                page("/a", html("/b")),
                page("/b", html("/c")),
                page("/c", html("/c")),
                page("/d", html("/e")),
                page("/e", html("/d")),
                page("/f", html("/d")),
                page("/g", html()),
                page("/h", html("/g")),
            ],
        ).stdout
    )


def test_conflicts_unknown_and_external(tmp_path):
    result = run(
        tmp_path,
        [
            page("/a", html("/b", "/c")),
            page("/b", None),
            page("/c", html("https://external.example/c")),
            page("/d", html("/a")),
            page("/e", html("/b")),
            page("/f", html("/missing")),
            page("/g", html("/g", "/g")),
        ],
    )
    assert result.exit_code == 5, result.output
    rows = {r["url"]: r for r in json.loads(result.stdout)["data"]["pages"]}
    assert rows[SITE + "/a"]["declaration_state"] == "conflicting"
    assert rows[SITE + "/d"]["terminal_state"] == "conflicting"
    assert rows[SITE + "/e"]["terminal_state"] == "unknown"
    assert rows[SITE + "/c"]["terminal_state"] == "external_target"
    assert rows[SITE + "/f"]["terminal_state"] == "unlisted_target"
    assert rows[SITE + "/g"]["declaration_count"] == 2
    assert rows[SITE + "/g"]["declaration_state"] == "self"


@pytest.mark.parametrize(
    "body",
    [
        "<html><head><link rel='canonical' href='/a'>",
        "<html><head><base href='/other/'><link rel='canonical' href='a'>"
        "</head><body></body></html>",
        html("javascript:alert(1)"),
        html("/a#fragment"),
        "<html><head><link rel='canonical' href='/a' href='/b'></head><body></body></html>",
    ],
)
def test_ambiguous_snapshot_is_unknown(tmp_path, body):
    result = run(tmp_path, [page("/a", body)])
    assert result.exit_code == 5, result.output
    row = json.loads(result.stdout)["data"]["pages"][0]
    assert row["declaration_state"] == "unknown"
    assert row["targets"] is None


def test_invalid_manifest(tmp_path):
    result = run(tmp_path, [page("/a", html()), page("/a", html())])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["ok"] is False


def test_relative_query_targets_and_direct_head_scope(tmp_path):
    result = run(
        tmp_path,
        [
            page("/dir/a", html("b?x=1", "/dir/b?x=1")),
            page("/dir/b?x=1", html("/dir/b?x=1")),
            page("/dir/b?x=2", html()),
            page(
                "/body", '<html><head></head><body><link rel="canonical" href="/a"></body></html>'
            ),
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    rows = {r["url"]: r for r in data["pages"]}
    assert rows[SITE + "/dir/a"]["targets"] == [SITE + "/dir/b?x=1"]
    assert rows[SITE + "/dir/a"]["declaration_count"] == 2
    assert data["counts"]["duplicate_declaration_pages"] == 1
    assert rows[SITE + "/dir/b?x=2"]["declaration_state"] == "no_declaration"
    assert rows[SITE + "/body"]["declaration_state"] == "no_declaration"


def test_declaration_cap(tmp_path):
    result = run(tmp_path, [page("/a", html(*(["/a"] * MAX_DECLARATIONS)))])
    assert result.exit_code == 0
    result = run(tmp_path, [page("/a", html(*(["/a"] * (MAX_DECLARATIONS + 1))))])
    assert result.exit_code == 5
    assert json.loads(result.stdout)["data"]["pages"][0]["targets"] is None


def test_manifest_byte_limit_and_duplicate_keys():
    with pytest.raises(SeoError, match="2000000"):
        inspect_canonicals(b" " * (MAX_BYTES + 1))
    with pytest.raises(SeoError, match="invalid canonical manifest"):
        inspect_canonicals(b'{"version":1,"version":1}')
