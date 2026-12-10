"""Multi-graph semantic search transport, provenance and boundedness."""

import hashlib
import json

import httpx
import pytest
from test_evidence_graph import RULE, A, B, fixture
from typer.testing import CliRunner

from lv24_seo.analysis.knowledge_index import build_knowledge_index
from lv24_seo.analysis.multi_graph import search_graphs
from lv24_seo.cli.main import app
from lv24_seo.core.errors import SeoError
from lv24_seo.store import Store


@pytest.fixture
def graphs(tmp_path):
    db, ids, _, _ = fixture(tmp_path)
    entries = []
    for name, root in (("a", A), ("b", B)):
        index = tmp_path / (name + ".sqlite3")
        sha = build_knowledge_index(db, *ids, root, index=index)["data"]["graph_sha256"]
        build_knowledge_index(db, *ids, root, index=index, allow_write=True, expected_sha256=sha)
        entries.append({"file": index.name, "graph_sha256": sha})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "graphs": entries}), encoding="utf-8")
    sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return db, manifest, sha, entries


@pytest.mark.parametrize("hybrid", [False, True])
def test_semantic_global_ranking(graphs, tmp_path, monkeypatch, hybrid):
    db, manifest, sha, entries = graphs
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    inputs = []

    def handler(req):
        assert str(req.url) == "http://127.0.0.1:1234/v1/embeddings"
        body = json.loads(req.content)
        assert set(body) == {"model", "input"} and body["model"] == "mock"
        inputs.extend(body["input"])
        values = [[1, 0] if "noindex" in text else [0, 1] for text in body["input"]]
        result = {
            "model": "mock",
            "data": [{"index": i, "embedding": v} for i, v in enumerate(values)],
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(result).encode()))

    monkeypatch.setattr(
        "lv24_seo.analysis.retrieval._local_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler), trust_env=False),
    )
    args = {"manifest_sha256": sha, "model": "mock", "hybrid": hybrid, "limit": 20}
    r = search_graphs(manifest, "noindex", source_db=db, **args)
    data = r["data"]
    assert data["ranking_profile"] == (
        "multi_graph_rrf_k60_v1" if hybrid else "multi_graph_cosine_v1"
    )
    assert data["embedding_dimensions"] == 2 and not data["execution_authorized"]
    assert r["meta"]["total"] == data["candidate_nodes"]
    assert len(inputs) == data["candidate_nodes"] + 1 and inputs[-1] == "noindex"
    assert not any("example.com" in t for t in inputs)
    pairs = [(h["graph_sha256"], h["node"]["id"]) for h in data["hits"]]
    assert len(pairs) == len(set(pairs)) == 20
    assert {g for g, _ in pairs} == {e["graph_sha256"] for e in entries}
    assert data["hits"][0]["node"].get("rule_id") == RULE
    cli = [
        "report",
        "knowledge-multi-search",
        "--manifest",
        str(manifest),
        "--manifest-sha256",
        sha,
        "--query",
        "noindex",
        "--limit",
        "20",
        "--local-embedding-model",
        "mock",
        "--json",
    ]
    result = CliRunner().invoke(app, cli + (["--hybrid"] if hybrid else []))
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["hits"] == data["hits"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_semantic_preflight_refuses_before_model(graphs, monkeypatch):
    db, manifest, sha, _ = graphs
    monkeypatch.setattr(
        "lv24_seo.analysis.multi_graph._embedding",
        lambda *args: pytest.fail("unexpected model call"),
    )
    with pytest.raises(SeoError, match="explicit embedding model"):
        search_graphs(manifest, "page", manifest_sha256=sha, hybrid=True)
    with pytest.raises(SeoError, match="explicit embedding model"):
        search_graphs(manifest, "page", manifest_sha256=sha, port=1234)
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.multi_graph.MAX_SEMANTIC_TOTAL", 1)
        with pytest.raises(SeoError, match="node budget"):
            search_graphs(manifest, "page", manifest_sha256=sha, model="mock")
    with Store(db) as store:
        store.upsert_issue(RULE, "high", "property", A)
    with pytest.raises(SeoError, match="source changed"):
        search_graphs(manifest, "page", manifest_sha256=sha, source_db=db, model="mock")
