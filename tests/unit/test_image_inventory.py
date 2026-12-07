"""Static image observations must not infer measurements or disclose raw attributes."""

import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.image_inventory import MAX_ITEMS, inspect_images
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError


def html(body):
    return ("<html><head></head><body>" + body + "</body></html>").encode()


def test_declarations_not_measurements():
    raw = html(
        '<picture><source type="image/avif" srcset="private.avif 2x" media="(min-width: 1px)">'
        '<img src="https://example.com/secret.JPG?token=private" alt="secret alt" width="640" '
        'height="480" loading="LAZY" fetchpriority="high" srcset="x.webp 1x" sizes="100vw">'
        '</picture><img src="data:image/png;base64,PRIVATE" alt="" width="0" height="50%">'
        '<img src="relative.webp" width="-1"><video><source src="video.mp4"></video>'
        '<template><img src="hidden.png"></template>'
        '<noscript><img src="inactive.png"></noscript>'
    )
    p = inspect_images(raw, strict=True)
    assert envelope_exit_code(p) == 0
    data = p["data"]
    assert data["counts"] == {
        "images": 3,
        "picture_sources": 1,
        "missing_alt": 1,
        "empty_alt": 1,
        "without_positive_dimensions": 2,
        "srcset_present": 1,
        "loading_conflicts": 1,
    }
    a, b, c = data["images"]
    assert a["format_hint"] == "jpeg"
    assert a["width"] == {"state": "positive", "value": 640}
    assert a["picture_child"] is True
    assert b["format_hint"] == "unknown"
    assert b["width"] == {"state": "zero", "value": 0}
    assert b["height"]["state"] == "invalid_or_out_of_scope"
    assert c["format_hint"] == "webp"
    assert c["height"]["state"] == "absent"
    assert data["picture_sources"][0]["type_hint"] == "image/avif"
    assert all(
        row[k] is None
        for row in data["images"]
        for k in ("actual_width", "actual_height", "asset_bytes")
    )
    output = json.dumps(p)
    for secret in ("secret.JPG", "secret alt", "PRIVATE", "token=private", "private.avif"):
        assert secret not in output
    assert inspect_images(raw, strict=True) == p


@pytest.mark.parametrize(
    "raw",
    [
        b"<html><body><img>",
        html('<img src="a.png" src="b.png">'),
        html("<img>" * (MAX_ITEMS + 1)),
    ],
)
def test_incomplete_is_unknown(raw):
    p = inspect_images(raw, strict=True)
    assert envelope_exit_code(p) == 5
    assert p["data"]["state"] == "unknown"
    assert p["data"]["images"] is None
    assert p["data"]["counts"] is None


def test_empty_is_observed_and_invalid_input_rejected():
    assert inspect_images(html(""), strict=True)["data"]["counts"]["images"] == 0
    with pytest.raises(SeoError):
        inspect_images(b" " * 500001)
    with pytest.raises(SeoError):
        inspect_images(b"\xff")


def test_cli_read_only(tmp_path):
    file = tmp_path / "page.html"
    raw = html('<img width="80" height="40" alt="">')
    file.write_bytes(raw)
    result = CliRunner().invoke(
        app, ["geo", "images", "--file", str(file), "--strict", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["profile"] == "static_image_inventory_v1"
    assert file.read_bytes() == raw
    assert list(tmp_path.iterdir()) == [file]


def test_exact_inventory_cap_and_unknown_tokens():
    payload = inspect_images(html("<img>" * MAX_ITEMS), strict=True)
    assert envelope_exit_code(payload) == 0
    assert payload["data"]["counts"]["images"] == MAX_ITEMS
    data = inspect_images(
        html('<img loading="unknown" fetchpriority="urgent" srcset="" sizes=" ">'),
        strict=True,
    )["data"]
    row = data["images"][0]
    assert row["loading"] == "invalid"
    assert row["fetchpriority"] == "invalid"
    assert row["srcset"] == "empty"
    assert row["sizes"] == "empty"
    assert row["loading_conflict"] is False
