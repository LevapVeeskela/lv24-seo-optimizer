"""Explicit editorial assignments; missing edges are not inferred from unknown sources."""

import hashlib
import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.clusters import MAX_BYTES, inspect_clusters
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError

ROOT = "https://example.com"


def manifest():
    return {
        "version": 1,
        "origin": ROOT,
        "hubs": {"SEO": ROOT + "/guide", "Other": ROOT + "/other"},
        "pages": [
            {
                "url": ROOT + "/guide",
                "cluster": "SEO",
                "links": [ROOT + "/a#one", ROOT + "/a#two", ROOT + "/other"],
            },
            {"url": ROOT + "/a", "cluster": "SEO", "links": None},
            {"url": ROOT + "/b", "cluster": "SEO", "links": []},
            {"url": ROOT + "/other", "cluster": "Other", "links": [ROOT + "/outside"]},
        ],
    }


def raw(value):
    return json.dumps(value).encode()


def test_observed_edges_unknown_and_missing():
    content = raw(manifest())
    result = inspect_clusters(content, strict=True)
    data = result["data"]
    seo = next(c for c in data["clusters"] if c["cluster"] == "SEO")
    assert seo["expected_edges"] == 4
    assert seo["observed_edges"] == 1
    assert seo["unknown_edges"] == [{"source": ROOT + "/a", "target": ROOT + "/guide"}]
    assert len(seo["missing_in_observed_source"]) == 2
    assert data["counts"]["within_cluster_edges"] == 1
    assert data["counts"]["cross_cluster_edges"] == 1
    assert data["counts"]["outside_manifest_edges"] == 1
    assert data["inbound_complete_within_manifest"] is False
    assert data["zero_observed_inbound"] == [ROOT + "/b", ROOT + "/guide"]
    assert result["meta"]["source_sha256"] == hashlib.sha256(content).hexdigest()
    assert envelope_exit_code(result) == 5


def test_observed_empty_is_distinct_from_unknown():
    value = manifest()
    value["pages"][1]["links"] = []
    result = inspect_clusters(raw(value), strict=True)
    assert result["meta"]["complete"] is True
    assert result["data"]["inbound_complete_within_manifest"] is True
    assert envelope_exit_code(result) == 0


@pytest.mark.parametrize("kind", ["alias", "off_origin", "missing_hub", "wrong_cluster", "bad_link"])
def test_invalid_manifest(kind):
    value = manifest()
    if kind == "alias":
        value["pages"].append(
            {"url": "https://EXAMPLE.com:443/a#x", "cluster": "SEO", "links": []}
        )
    elif kind == "off_origin":
        value["pages"][0]["url"] = "http://example.com/guide"
    elif kind == "missing_hub":
        value["hubs"]["SEO"] = ROOT + "/missing"
    elif kind == "wrong_cluster":
        value["hubs"]["SEO"] = ROOT + "/other"
    else:
        value["pages"][1]["links"] = ["/relative"]
    with pytest.raises(SeoError):
        inspect_clusters(raw(value))


def test_cli_and_invalid_bytes(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_bytes(raw(manifest()))
    args = ["geo", "clusters", "--manifest", str(path), "--strict", "--json"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 5, result.stdout
    assert json.loads(result.stdout)["data"]["profile"] == "editorial_cluster_links_v1"
    for content in (b"\xff", b"x" * (MAX_BYTES + 1), b'{"version":1,"version":1}'):
        with pytest.raises(SeoError):
            inspect_clusters(content)
