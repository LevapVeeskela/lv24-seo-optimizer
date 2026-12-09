"""Retrieval benchmark: fixed labels, safe lexical syntax and optional loopback."""

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from lv24_seo.analysis.retrieval import _metrics, _rrf, evaluate_retrieval
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError


def manifest():
    return {
        "version": 1,
        "documents": [
            {"id": "a", "text": "canonical URL duplicate page"},
            {"id": "b", "text": "canonical URL duplicate page"},
            {"id": "c", "text": "indexing robots exclusions"},
        ],
        "queries": [
            {"id": "q1", "text": "canonical", "group": "exact", "relevance": {"a": 2, "b": 1}},
            {"id": "q2", "text": "nonmatching", "group": "paraphrase", "relevance": {"c": 2}},
        ],
    }


def raw(m=None):
    return json.dumps(m if m is not None else manifest()).encode()


def test_lexical_ties_metrics_and_zero_results():
    p = evaluate_retrieval(raw(), k=1)
    assert p["data"]["rows"][0]["lexical"]["ranking"] == ["a"]
    assert p["data"]["rows"][0]["lexical"]["metrics"] == {"recall": 0.5, "mrr": 1.0, "ndcg": 1.0}
    assert p["data"]["rows"][1]["lexical"]["ranking"] == []
    assert p["data"]["lexical"]["overall"]["ndcg"] == 0.5
    assert p["data"]["embedding"] is None
    assert p["meta"]["request_count"] == 0
    assert p["data"]["model_promotion_authorized"] is False
    assert evaluate_retrieval(raw(), k=1) == p


def test_metric_graded_order():
    assert _metrics(["b", "a"], {"a": 2, "b": 1}, 2)["ndcg"] < 1
    assert _metrics(["x", "a"], {"a": 2, "b": 1}, 2)["mrr"] == 0.5


@pytest.mark.parametrize(
    "kind", ["dup", "missing_label", "boolean_grade", "group", "extra", "bad_id"]
)
def test_invalid_manifest(kind):
    m = manifest()
    if kind == "dup":
        m["documents"].append(m["documents"][0])
    if kind == "missing_label":
        m["queries"][0]["relevance"] = {"absent": 1}
    if kind == "boolean_grade":
        m["queries"][0]["relevance"] = {"a": True}
    if kind == "group":
        m["queries"][0]["group"] = "invented"
    if kind == "extra":
        m["documents"][0]["extra"] = 1
    if kind == "bad_id":
        m["documents"][0]["id"] = "a b"
    with pytest.raises(SeoError):
        evaluate_retrieval(raw(m))


def test_fts_expression_is_literal_tokens():
    m = manifest()
    m["queries"][0]["text"] = '") OR * NEAR( canonical'
    p = evaluate_retrieval(raw(m), k=2)
    assert p["data"]["rows"][0]["lexical"]["ranking"] == ["a", "b"]


def test_local_mock_exact_text_only(monkeypatch):
    calls = []

    def handler(req):
        assert str(req.url) == "http://127.0.0.1:1234/v1/embeddings"
        body = json.loads(req.content)
        assert set(body) == {"model", "input"} and body["model"] == "mock-model"
        calls.extend(body["input"])
        values = [
            [0, 1] if text in {"nonmatching", "indexing robots exclusions"} else [1, 0]
            for text in body["input"]
        ]
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                json.dumps(
                    {
                        "model": "mock-model",
                        "data": [{"index": i, "embedding": v} for i, v in enumerate(values)],
                    }
                ).encode()
            ),
        )

    monkeypatch.setattr(
        "lv24_seo.analysis.retrieval._local_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler), trust_env=False),
    )
    p = evaluate_retrieval(raw(), k=1, model="mock-model")
    assert p["data"]["embedding"]["overall"]["ndcg"] == 1
    assert p["data"]["ndcg_delta"] == 0.5
    assert p["meta"]["request_count"] == 1
    assert calls == [r["text"] for r in manifest()["documents"] + manifest()["queries"]]
    assert p["data"]["model_promotion_authorized"] is False


def test_invalid_embedding_no_fallback(monkeypatch):
    monkeypatch.setattr(
        "lv24_seo.analysis.retrieval._local_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(302, headers={"Location": "https://example.com"})
            ),
            trust_env=False,
            follow_redirects=False,
        ),
    )
    with pytest.raises(SeoError, match="local embedding"):
        evaluate_retrieval(raw(), model="mock")
    with pytest.raises(SeoError, match="requires model"):
        evaluate_retrieval(raw(), port=1234)


def test_cli_read_only(tmp_path: Path):
    p = tmp_path / "manifest.json"
    data = raw()
    p.write_bytes(data)
    result = CliRunner().invoke(app, ["geo", "retrieval-benchmark", "--manifest", str(p), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == evaluate_retrieval(data)["data"]
    assert p.read_bytes() == data


def test_rrf_agreement_and_deterministic_ties():
    assert _rrf(["a", "b"], ["b", "c"], 3) == ["b", "a", "c"]
    assert _rrf(["b"], ["a"], 2) == ["a", "b"]
    assert _rrf([], ["c", "a", "b"], 2) == ["c", "a"]
    assert _rrf(["a", "a", "b"], ["b"], 2) == ["b", "a"]


def test_hybrid_requires_model():
    with pytest.raises(SeoError, match="requires an explicit embedding model"):
        evaluate_retrieval(raw(), hybrid=True)


def test_hybrid_uses_full_rankings_without_altering_baselines(monkeypatch, tmp_path):
    depths = []

    def embed(docs, queries, model, port, k):
        depths.append(k)
        return {"q1": ["c", "b", "a"][:k], "q2": ["c", "b", "a"][:k]}, 1, 2

    monkeypatch.setattr("lv24_seo.analysis.retrieval._embedding", embed)
    plain = evaluate_retrieval(raw(), k=1, model="mock")
    fused = evaluate_retrieval(raw(), k=1, model="mock", hybrid=True)
    assert depths == [1, 3]
    assert fused["data"]["lexical"] == plain["data"]["lexical"]
    assert fused["data"]["embedding"] == plain["data"]["embedding"]
    assert "hybrid" not in plain["data"]
    assert fused["data"]["hybrid_candidate_depth"] == 3
    assert fused["data"]["rows"][0]["hybrid"]["ranking"] == ["a"]
    assert fused["data"]["rows"][1]["hybrid"]["ranking"] == ["c"]
    assert fused["data"]["model_promotion_authorized"] is False
    assert fused["meta"]["request_count"] == 1
    f = tmp_path / "manifest.json"
    f.write_bytes(raw())
    result = CliRunner().invoke(
        app,
        [
            "geo",
            "retrieval-benchmark",
            "--manifest",
            str(f),
            "--k",
            "1",
            "--local-embedding-model",
            "mock",
            "--hybrid",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == fused["data"]
    assert f.read_bytes() == raw()
