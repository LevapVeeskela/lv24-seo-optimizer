"""Offline parity observations, never a renderer or network crawler."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.render_check import compare_rendered

URL = "https://render-fixture.invalid/"
RAW = (
    b'<html><head><title>Shell</title><link rel="canonical" href="/shell">'
    b"</head><body></body></html>"
)
NEW = (
    b'<html><head><title>Product</title><link rel="canonical" href="/product">'
    b'<meta name="robots" content="noindex"></head><body><h1>Product</h1>'
    b'<a href="/detail">Details</a></body></html>'
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def compare(raw=RAW, new=NEW, **kwargs):
    return compare_rendered(
        raw, new, url=URL, raw_sha256=digest(raw), rendered_sha256=digest(new), **kwargs
    )


def test_changes_and_noindex_transition():
    p = compare(strict=True)
    data = p["data"]
    assert data["state"] == "changed"
    assert set(data["changed_signals"]) == {
        "title",
        "canonical",
        "meta_robots",
        "links",
        "h1",
        "word_count",
    }
    assert data["link_delta"] == {"added": 1, "removed": 0}
    assert data["raw"]["signals"]["meta_robots"]["noindex_or_none"] is False
    assert data["rendered"]["signals"]["meta_robots"]["noindex_or_none"] is True
    assert not data["rendering_verified"] and not data["execution_authorized"]
    assert p["meta"]["request_count"] == 0 and envelope_exit_code(p) == 0
    assert compare(RAW, RAW)["data"]["state"] == "unchanged"


@pytest.mark.parametrize("bad", [b"", b"<html><head></head><body>", b"<div>partial</div>"])
def test_partial_is_unknown(bad):
    p = compare(RAW, bad, strict=True)
    assert p["data"]["state"] == "unknown"
    assert p["data"]["changed_signals"] is None
    assert p["data"]["link_delta"] is None
    assert envelope_exit_code(p) == 5


def test_hash_and_encoding_and_budget_refusals():
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        compare_rendered(RAW, NEW, url=URL, raw_sha256="0" * 64, rendered_sha256=digest(NEW))
    with pytest.raises(SeoError, match="UTF-8"):
        compare(RAW, b"\xff")
    with pytest.raises(SeoError, match="byte limit"):
        compare(RAW, b"a" * 500001)


def test_cli_read_only(tmp_path):
    raw = tmp_path / "raw.html"
    new = tmp_path / "rendered.html"
    raw.write_bytes(RAW)
    new.write_bytes(NEW)
    argv = [
        "report",
        "render-parity",
        "--raw",
        str(raw),
        "--rendered",
        str(new),
        "--url",
        URL,
        "--raw-sha256",
        digest(RAW),
        "--rendered-sha256",
        digest(NEW),
        "--strict",
        "--json",
    ]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == compare(strict=True)["data"]
    assert raw.read_bytes() == RAW and new.read_bytes() == NEW
    assert len(list(tmp_path.iterdir())) == 2
