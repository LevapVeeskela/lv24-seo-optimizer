import json

import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.topics import inspect_topics
from lv24_seo.cli.main import app
from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import SeoError


def inventory(origin, rows):
    return {
        "origin": origin,
        "pages": [
            {"url": origin + "/" + str(i), "headings": headings} for i, headings in enumerate(rows)
        ],
    }


def manifest():
    return {
        "version": 1,
        "site": inventory(
            "https://example.com",
            [
                ["Technical SEO crawl audit"],
                ["Technical SEO crawl reports"],
                ["Unrelated gardening"],
                None,
            ],
        ),
        "competitors": [
            inventory(
                "https://other.example",
                [
                    ["technical seo crawl audit", "Schema eligibility checklist"],
                    ["SCHEMA eligibility checklist"],
                    None,
                ],
            )
        ],
    }


def raw(value):
    return json.dumps(value, ensure_ascii=False).encode()


def test_clusters_and_gap_unknown():
    result = inspect_topics(raw(manifest()), strict=True)
    data = result["data"]
    assert data["counts"]["cluster_candidates"] == 1
    assert data["cluster_candidates"][0]["pages"] == [
        "https://example.com/0",
        "https://example.com/1",
    ]
    assert data["cluster_candidates"][0]["shared_tokens"] == ["crawl", "seo", "technical"]
    assert data["counts"]["unknown_sources"] == 2
    assert data["gap_candidates"] == [
        {
            "heading_phrase": "schema eligibility checklist",
            "competitor_page_count": 2,
            "example_pages": ["https://other.example/0", "https://other.example/1"],
            "own_state": "unknown",
        }
    ]
    assert envelope_exit_code(result) == 5


def test_observed_empty_and_multilingual():
    value = manifest()
    value["site"] = inventory(
        "https://example.com",
        [
            ["Анализ поискового трафика"],
            ["АНАЛИЗ ПОИСКОВОГО ТРАФИКА"],
            ["搜索引擎优化指南"],
            ["搜索引擎优化指南"],
            [],
        ],
    )
    value["competitors"] = [
        inventory("https://other.example", [["анализ поискового трафика", "其他主题"]])
    ]
    result = inspect_topics(raw(value), strict=True)
    assert result["data"]["counts"]["cluster_candidates"] == 2
    assert result["data"]["gap_candidates"][0]["own_state"] == "not_observed_in_supplied_pages"
    assert envelope_exit_code(result) == 0


@pytest.mark.parametrize("kind", ["duplicate", "origin", "headings", "off_origin", "version"])
def test_invalid(kind):
    value = manifest()
    if kind == "duplicate":
        value["site"]["pages"].append(value["site"]["pages"][0])
    elif kind == "origin":
        value["competitors"].append(value["site"])
    elif kind == "headings":
        value["site"]["pages"][0]["headings"] = "not a list"
    elif kind == "off_origin":
        value["site"]["pages"][0]["url"] = "https://other.example/a"
    else:
        value["version"] = True
    with pytest.raises(SeoError):
        inspect_topics(raw(value))


def test_cli(tmp_path):
    path = tmp_path / "topics.json"
    path.write_bytes(raw(manifest()))
    result = CliRunner().invoke(
        app, ["geo", "topics", "--manifest", str(path), "--strict", "--json"]
    )
    assert result.exit_code == 5, result.stdout
    assert json.loads(result.stdout)["data"]["profile"] == "observed_heading_topics_v1"
