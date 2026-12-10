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


@pytest.fixture
def cached_graphs(graphs, tmp_path, monkeypatch):
    from lv24_seo.analysis.knowledge_vectors import build_vectors

    db, manifest, sha, entries = graphs
    calls = []

    def encoder(inputs, model, port):
        calls.append(inputs)
        assert model == "mock" and port == 1234
        return [[1.0, 0.0] if "noindex" in text else [0.0, 1.0] for text in inputs], 1, 2

    monkeypatch.setattr("lv24_seo.analysis.knowledge_vectors._encode_inputs", encoder)
    monkeypatch.setattr("lv24_seo.analysis.multi_graph._encode_inputs", encoder)
    monkeypatch.setattr("lv24_seo.analysis.retrieval._encode_inputs", encoder)
    for entry in entries:
        name = entry["file"].replace(".sqlite3", ".json")
        report = build_vectors(
            tmp_path / entry["file"],
            tmp_path / name,
            graph_sha256=entry["graph_sha256"],
            model="mock",
            allow_write=True,
        )
        entry.update(vector_file=name, vector_sha256=report["data"]["vector_sha256"])
    assert len(calls) == 2
    calls.clear()
    cached = tmp_path / "cached.json"
    cached.write_text(json.dumps({"version": 2, "graphs": entries}), encoding="utf-8")
    return (
        db,
        manifest,
        sha,
        cached,
        hashlib.sha256(cached.read_bytes()).hexdigest(),
        entries,
        calls,
    )


@pytest.mark.parametrize("hybrid", [False, True])
def test_cached_multi_equivalence(cached_graphs, tmp_path, hybrid):
    db, manifest, sha, cached, cs, entries, calls = cached_graphs
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    args = {"source_db": db, "model": "mock", "hybrid": hybrid, "limit": 20}
    a = search_graphs(manifest, "noindex", manifest_sha256=sha, **args)
    b = search_graphs(cached, "noindex", manifest_sha256=cs, **args)
    assert a["data"]["hits"] == b["data"]["hits"]
    assert a["meta"]["total"] == b["meta"]["total"]
    assert len(calls[0]) == a["data"]["candidate_nodes"] + 1
    assert len(calls[1]) == len(entries) + 1
    assert b["data"]["compatibility_probes"] == 2 and b["data"]["vector_cache"] == "verified"
    assert b["meta"]["request_count"] == 1
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_cached_multi_refusals_before_encoding(cached_graphs, tmp_path, monkeypatch):
    _db, _, _, cached, cs, entries, calls = cached_graphs

    def search(**kwargs):
        return search_graphs(cached, "noindex", manifest_sha256=cs, **kwargs)

    with pytest.raises(SeoError, match="explicit embedding model"):
        search()
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.multi_graph.MAX_CACHE_TOTAL_BYTES", 1)
        with pytest.raises(SeoError, match="byte budget"):
            search(model="mock")
    with monkeypatch.context() as m:
        m.setattr("lv24_seo.analysis.multi_graph.MAX_CACHED_TOTAL", 1)
        with pytest.raises(SeoError, match="node budget"):
            search(model="mock")
    with pytest.raises(SeoError, match="identity mismatch"):
        search(model="other")
    path = tmp_path / entries[-1]["vector_file"]
    raw = path.read_bytes()
    path.write_bytes(raw + b" ")
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        search(model="mock")
    path.write_bytes(raw)
    assert not calls
    monkeypatch.setattr(
        "lv24_seo.analysis.multi_graph._encode_inputs",
        lambda inputs, model, port: ([[0.6, 0.8]] * len(inputs), 1, 2),
    )
    with pytest.raises(SeoError, match="compatibility probe"):
        search(model="mock")
    assert path.read_bytes() == raw


@pytest.mark.parametrize("name", ["../cache.json", "a/b.json", "CON.json", "x:alt.json"])
def test_cached_multi_rejects_bad_names(cached_graphs, name):
    _, _, _, cached, _, entries, calls = cached_graphs
    entries[0]["vector_file"] = name
    raw = json.dumps({"version": 2, "graphs": entries}).encode()
    cached.write_bytes(raw)
    with pytest.raises(SeoError, match="vector artifact name"):
        search_graphs(
            cached, "noindex", manifest_sha256=hashlib.sha256(raw).hexdigest(), model="mock"
        )
    assert not calls


def test_ann_cached_full_budget_matches_exact(cached_graphs, tmp_path):
    db, _, _, cached, cs, _, calls = cached_graphs
    args = {"source_db": db, "model": "mock", "limit": 10, "manifest_sha256": cs}
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    exact = search_graphs(cached, "noindex", **args)
    full = search_graphs(cached, "noindex", **args, ann_candidates=1024)
    short = search_graphs(cached, "noindex", **args, ann_candidates=10)
    assert exact["data"]["hits"] == full["data"]["hits"]
    assert full["data"]["ann"] == {
        "candidate_budget": 1024,
        "exact_scores": exact["data"]["candidate_nodes"],
        "approximate": False,
        "persistent_index": False,
    }
    assert short["data"]["ann"]["exact_scores"] == 10
    assert short["data"]["ann"]["approximate"]
    assert len(short["data"]["hits"]) == 10
    assert short["data"]["ranking_profile"] == "multi_graph_sign_sketch_ann_v1"
    assert not short["data"]["model_promotion_authorized"]
    assert len(calls) == 3 and all(len(c) == 3 for c in calls)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_ann_invalid_modes_refused_before_model(cached_graphs):
    _, manifest, sha, cached, cs, _, calls = cached_graphs
    for extra in (
        {"ann_candidates": 1},
        {"ann_candidates": 1025},
        {"ann_candidates": 20, "hybrid": True},
    ):
        with pytest.raises(SeoError, match="ANN"):
            search_graphs(cached, "page", manifest_sha256=cs, model="mock", **extra)
    with pytest.raises(SeoError, match="ANN"):
        search_graphs(manifest, "page", manifest_sha256=sha, model="mock", ann_candidates=20)
    assert not calls


def test_ann_cli_explicit_and_no_hybrid(cached_graphs):
    _, _, _, cached, cs, _, calls = cached_graphs
    argv = [
        "report",
        "knowledge-multi-search",
        "--manifest",
        str(cached),
        "--manifest-sha256",
        cs,
        "--query",
        "noindex",
        "--limit",
        "10",
        "--local-embedding-model",
        "mock",
        "--ann-candidates",
        "10",
        "--json",
    ]
    runner = CliRunner()
    result = runner.invoke(app, argv)
    assert result.exit_code == 0, result.output
    p = json.loads(result.stdout)
    assert p["data"]["ann"]["approximate"] and p["data"]["ann"]["exact_scores"] == 10
    assert runner.invoke(app, [*argv, "--hybrid"]).exit_code == 2
    assert len(calls) == 1


def test_persistent_ann_preview_build_reuse(cached_graphs, tmp_path, monkeypatch):
    _, _, _, cached, cs, _, calls = cached_graphs
    output = tmp_path / "sketch.json"
    argv = [
        "report",
        "knowledge-ann-build",
        "--manifest",
        str(cached),
        "--manifest-sha256",
        cs,
        "--output",
        str(output),
        "--local-embedding-model",
        "mock",
        "--json",
    ]
    runner = CliRunner()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    preview = runner.invoke(app, argv)
    assert preview.exit_code == 0, preview.output
    receipt = json.loads(preview.stdout)["data"]
    assert not receipt["created"] and not output.exists() and not calls
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    assert runner.invoke(app, [*argv, "--allow-write"]).exit_code == 2
    assert not output.exists()
    digest = receipt["artifact_sha256"]
    built = runner.invoke(app, [*argv, "--allow-write", "--expected-sha256", digest])
    assert built.exit_code == 0, built.output
    assert hashlib.sha256(output.read_bytes()).hexdigest() == digest
    assert not calls
    assert runner.invoke(app, [*argv, "--allow-write", "--expected-sha256", digest]).exit_code == 2
    args = {"manifest_sha256": cs, "model": "mock", "limit": 10, "ann_candidates": 10}
    transient = search_graphs(cached, "noindex", **args)
    from lv24_seo.analysis import ann

    original = ann._signature
    seen = []

    def query_only(vector):
        seen.append(vector)
        return original(vector)

    monkeypatch.setattr(ann, "_signature", query_only)
    persisted = search_graphs(cached, "noindex", **args, ann_index=output, ann_index_sha256=digest)
    assert len(seen) == 1
    assert persisted["data"]["hits"] == transient["data"]["hits"]
    assert persisted["data"]["ann"]["persistent_index"]
    assert persisted["data"]["ann"]["artifact_sha256"] == digest
    assert {
        p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file() and p != output
    } == before
    assert hashlib.sha256(output.read_bytes()).hexdigest() == digest


def test_persistent_ann_refuses_before_model(cached_graphs, tmp_path):
    _, _, _, cached, cs, _, calls = cached_graphs
    output = tmp_path / "sketch.json"
    args = {"manifest_sha256": cs, "model": "mock"}
    p = search_graphs(cached, "index", **args, _ann_build=(output, False, None))
    digest = p["data"]["artifact_sha256"]
    search_graphs(cached, "index", **args, _ann_build=(output, True, digest))
    raw = output.read_bytes()
    from lv24_seo.analysis.page_policy import encoded

    for key, value in (
        ("manifest_sha256", "0" * 64),
        ("model", "other"),
        ("dimensions", 999),
        ("ids", []),
        ("signatures", ["ff"] * p["data"]["node_count"]),
    ):
        data = json.loads(raw)
        data[key] = value
        bad = encoded(data)
        output.write_bytes(bad)
        with pytest.raises(SeoError, match="ANN artifact"):
            search_graphs(
                cached,
                "page",
                **args,
                ann_candidates=10,
                ann_index=output,
                ann_index_sha256=hashlib.sha256(bad).hexdigest(),
            )
    output.write_bytes(raw + b" ")
    with pytest.raises(SeoError, match="SHA-256 mismatch"):
        search_graphs(
            cached, "page", **args, ann_candidates=10, ann_index=output, ann_index_sha256=digest
        )
    output.write_bytes(raw)
    with pytest.raises(SeoError, match="ANN index"):
        search_graphs(cached, "page", **args, ann_candidates=10, ann_index=output)
    with pytest.raises(SeoError, match="ANN artifact"):
        search_graphs(cached, "index", **args, _ann_build=(tmp_path / "CON.json", False, None))
    assert not calls
