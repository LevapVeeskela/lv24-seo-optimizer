"""Tests for scope-aware observed hreflang topology."""

import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.hreflang_graph import inspect_hreflang
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError

EN = "https://example.com/en/"
RU = "https://example.ru/ru/"


def html(canonical, *entries):
    links = "".join(
        f'<link rel="alternate" hreflang="{lang}" href="{url}">' for lang, url in entries
    )
    return (
        f'<html><head><link rel="canonical" href="{canonical}">{links}</head><body></body></html>'
    )


def manifest(*pages):
    return json.dumps(
        {
            "version": 1,
            "origins": ["https://example.com", "https://example.ru"],
            "pages": [{"url": url, "html": body} for url, body in pages],
        }
    ).encode()


def test_reciprocal_multi_origin_cluster(tmp_path):
    entries = [("en", EN), ("ru", RU), ("X-DEFAULT", EN)]
    raw = manifest((EN, html(EN, *entries)), (RU, html(RU, *entries)))
    p = inspect_hreflang(raw, strict=True)
    assert envelope_exit_code(p) == 0
    data = p["data"]
    assert data["components"] == [{"members": [EN, RU], "observed_locale_conflicts": []}]
    assert data["counts"]["reciprocity"] == {"reciprocal": 3, "self": 3}
    assert data["counts"]["without_x_default"] == 0
    assert all(r["target_canonical_state"] == "self" for r in data["edges"])
    assert not data["site_wide_complete"]
    assert inspect_hreflang(raw, strict=True) == p
    f = tmp_path / "manifest.json"
    f.write_bytes(raw)
    result = CliRunner().invoke(
        app, ["geo", "hreflang", "--manifest", str(f), "--strict", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == data
    assert f.read_bytes() == raw


def test_observed_conflict_and_missing_return_not_unknown():
    raw = manifest(
        (EN, html(EN, ("en", EN), ("ru", RU), ("RU", EN))),
        (RU, html(EN, ("ru", RU))),
    )
    p = inspect_hreflang(raw, strict=True)
    assert envelope_exit_code(p) == 0
    d = p["data"]
    assert d["pages"][0]["conflicting_locales"] == ["ru"]
    edge = next(e for e in d["edges"] if e["source"] == EN and e["target"] == RU)
    assert edge["reciprocity"] == "missing_return"
    assert edge["target_canonical_state"] == "single"
    assert d["counts"]["without_x_default"] == 2


def test_unknown_and_unlisted_target():
    missing = "https://example.com/missing"
    raw = manifest(
        (
            EN,
            html(
                EN, ("en", EN), ("ru", RU), ("de", missing), ("fr", "https://external.example/fr")
            ),
        ),
        (RU, None),
    )
    p = inspect_hreflang(raw, strict=True)
    assert envelope_exit_code(p) == 5
    assert p["data"]["counts"]["reciprocity"] == {
        "outside_origins": 1,
        "self": 1,
        "unknown_target": 1,
        "unlisted_target": 1,
    }
    assert p["data"]["pages"][1]["alternates"] is None


def test_return_locale_mismatch():
    raw = manifest(
        (EN, html(EN, ("en", EN), ("ru", RU))),
        (RU, html(RU, ("ru", RU), ("de", EN))),
    )
    d = inspect_hreflang(raw)["data"]
    edge = next(e for e in d["edges"] if e["source"] == EN and e["target"] == RU)
    assert edge["reciprocity"] == "reciprocal"
    assert edge["return_locale"] == "mismatch"


@pytest.mark.parametrize(
    "body",
    [
        "<html><head>",
        html(EN, ("en_US", EN)),
        html(EN, ("en", EN + "#x")),
        "<html><head><base href='/other/'><link rel='alternate' hreflang='en' href='a'>"
        "</head><body></body></html>",
        html(EN, *([("en", EN)] * 51)),
    ],
)
def test_unsupported_snapshot_unknown(body):
    p = inspect_hreflang(manifest((EN, body)), strict=True)
    assert envelope_exit_code(p) == 5
    assert p["data"]["pages"][0]["alternates"] is None


def test_invalid_manifest_scope():
    with pytest.raises(SeoError):
        inspect_hreflang(manifest(("https://external.example/", None)))
    with pytest.raises(SeoError):
        inspect_hreflang(manifest((EN, None), (EN, None)))
