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


def embedding_manifest():
    value = {
        "version": 2,
        "site": inventory(
            "https://example.com",
            [["Search engine audit"], ["Аудит сайта"], ["Other"], None],
        ),
        "competitors": [inventory("https://other.example", [["Schema checklist"]])],
        "embedding_model": "synthetic-example-v1",
        "embedding_dimensions": 2,
        "embeddings": {
            "https://example.com/0": [1, 0],
            "https://example.com/1": [0.9, 0.435889894],
            "https://example.com/2": [0.62, 0.78460181],
            "https://example.com/3": None,
        },
    }
    return value


def test_embedding_complete_link_and_unknown():
    value = embedding_manifest()
    result = inspect_topics(raw(value), strict=True)
    data = result["data"]
    assert data["profile"] == "supplied_embedding_topics_v2"
    assert data["cluster_candidates"] == [
        {
            "pages": ["https://example.com/0", "https://example.com/1"],
            "min_pair_cosine": 0.9,
        }
    ]
    assert data["unassigned"] == ["https://example.com/2", "https://example.com/3"]
    assert data["unknown_embedding_sources"] == ["https://example.com/3"]
    assert data["gap_candidates"][0]["own_state"] == "unknown"
    assert envelope_exit_code(result) == 5
    value["site"]["pages"].reverse()
    value["embeddings"] = dict(reversed(list(value["embeddings"].items())))
    assert inspect_topics(raw(value), strict=True)["data"] == data


@pytest.mark.parametrize(
    "vector", [[0, 0], [True, 1], [1], [float("nan"), 0], [float("inf"), 0], ["1", 0]]
)
def test_invalid_embedding_vector(vector):
    value = embedding_manifest()
    value["embeddings"]["https://example.com/0"] = vector
    with pytest.raises(SeoError):
        inspect_topics(raw(value))


@pytest.mark.parametrize("kind", ["missing", "extra", "model", "dimensions", "unknown_heading"])
def test_invalid_embedding_metadata(kind):
    value = embedding_manifest()
    if kind == "missing":
        del value["embeddings"]["https://example.com/0"]
    elif kind == "extra":
        value["embeddings"]["https://other.example/0"] = [1, 0]
    elif kind == "model":
        value["embedding_model"] = " "
    elif kind == "dimensions":
        value["embedding_dimensions"] = True
    else:
        value["embeddings"]["https://example.com/3"] = [1, 0]
    with pytest.raises(SeoError):
        inspect_topics(raw(value))


def test_embedding_cli_and_mcp(tmp_path):
    from lv24_seo.mcp.evidence import run_evidence_analysis

    value = embedding_manifest()
    value["site"]["pages"].pop()
    del value["embeddings"]["https://example.com/3"]
    path = tmp_path / "topics.json"
    path.write_bytes(raw(value))
    result = CliRunner().invoke(
        app, ["geo", "topics", "--manifest", str(path), "--strict", "--json"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)["data"]
    assert data == run_evidence_analysis("topics", manifest=value, strict=True)["data"]
    assert data["gap_candidates"][0]["own_state"] == "not_observed_in_supplied_pages"


def test_local_encoder_cli(tmp_path, monkeypatch):
    import httpx

    from lv24_seo.analysis import topics

    value = manifest()
    path = tmp_path / "topics.json"
    path.write_bytes(raw(value))
    received = []

    def handler(request):
        assert str(request.url) == "http://127.0.0.1:1234/v1/embeddings"
        assert request.method == "POST"
        body = json.loads(request.content)
        received.append(body)
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                raw(
                    {
                        "model": "local-model",
                        "data": [
                            {"index": 2, "embedding": [0, 1]},
                            {"index": 1, "embedding": [1, 0.1]},
                            {"index": 0, "embedding": [1, 0]},
                        ],
                    }
                )
            ),
        )

    monkeypatch.setattr(
        topics, "_local_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = CliRunner().invoke(
        app,
        [
            "geo",
            "topics",
            "--manifest",
            str(path),
            "--local-embedding-model",
            "local-model",
            "--strict",
            "--json",
        ],
    )
    assert result.exit_code == 5, result.stdout
    payload = json.loads(result.stdout)
    assert payload["data"]["cluster_candidates"][0]["pages"] == [
        "https://example.com/0",
        "https://example.com/1",
    ]
    assert payload["data"]["unknown_embedding_sources"] == ["https://example.com/3"]
    assert payload["meta"]["source"] == "local_loopback_encoder"
    assert payload["meta"]["request_count"] == 1
    assert received == [
        {
            "model": "local-model",
            "input": [
                "technical seo crawl audit",
                "technical seo crawl reports",
                "unrelated gardening",
            ],
        }
    ]


@pytest.mark.parametrize(
    "kind",
    ["redirect", "wrong_model", "duplicate_index", "zero", "nonfinite", "dimension", "oversize"],
)
def test_local_encoder_fail_closed(tmp_path, monkeypatch, kind):
    import httpx

    from lv24_seo.analysis import topics
    from lv24_seo.core.errors import UPSTREAM_UNAVAILABLE

    path = tmp_path / "topics.json"
    path.write_bytes(raw(manifest()))

    def handler(request):
        data = {
            "model": "local-model",
            "data": [
                {"index": 0, "embedding": [1, 0]},
                {"index": 1, "embedding": [1, 0.1]},
                {"index": 2, "embedding": [0, 1]},
            ],
        }
        if kind == "redirect":
            return httpx.Response(302, headers={"location": "https://example.com"})
        if kind == "wrong_model":
            data["model"] = "another"
        elif kind == "duplicate_index":
            data["data"][1]["index"] = 0
        elif kind == "zero":
            data["data"][1]["embedding"] = [0, 0]
        elif kind == "nonfinite":
            data["data"][1]["embedding"] = [float("inf"), 1]
        elif kind == "dimension":
            data["data"][1]["embedding"] = [1, 0, 1]
        body = b"x" * 512_001 if kind == "oversize" else raw(data)
        return httpx.Response(200, stream=httpx.ByteStream(body))

    monkeypatch.setattr(
        topics, "_local_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(SeoError) as exc:
        topics.inspect_local_topics(path, model="local-model")
    assert exc.value.code == UPSTREAM_UNAVAILABLE


def test_local_encoder_rejects_invalid_input_before_network(tmp_path, monkeypatch):
    from lv24_seo.analysis import topics

    def forbidden():
        pytest.fail("network client created for invalid input")

    monkeypatch.setattr(topics, "_local_client", forbidden)
    path = tmp_path / "topics.json"
    value = manifest()
    value["site"]["pages"][0]["url"] = "https://other.example/0"
    path.write_bytes(raw(value))
    with pytest.raises(SeoError):
        topics.inspect_local_topics(path, model="local-model")
    value = embedding_manifest()
    path.write_bytes(raw(value))
    with pytest.raises(SeoError):
        topics.inspect_local_topics(path, model="local-model")
    result = CliRunner().invoke(
        app, ["geo", "topics", "--manifest", str(path), "--local-embedding-port", "1234", "--json"]
    )
    assert result.exit_code == 2
