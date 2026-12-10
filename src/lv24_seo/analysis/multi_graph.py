"""Bounded read-only federated lexical and semantic search of explicit immutable graph artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from lv24_seo.analysis.ann import SignSketchIndex
from lv24_seo.analysis.ann_artifact import build_sketch, load_sketch
from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.evidence_graph import inspect_evidence_graph
from lv24_seo.analysis.knowledge_index import (
    MAX_CACHED_NODES,
    MAX_HIT_EDGES,
    MAX_HITS,
    MAX_INDEX_BYTES,
    _documents,
    _error,
    _read_snapshot,
    _semantic_documents,
    _sidecars,
    _snapshot,
)
from lv24_seo.analysis.knowledge_vectors import MIN_PROBE_COSINE, load_verified_vectors
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.analysis.retrieval import _embedding, _encode_inputs, _rrf, _text, _tokens
from lv24_seo.core.envelope import partial

MAX_MANIFEST_BYTES = 16_384
MAX_GRAPHS = 8
MAX_TOTAL_NODES = 4096
MAX_SEMANTIC_TOTAL = 128
MAX_CACHED_TOTAL = 1024
MAX_CACHE_TOTAL_BYTES = 32_000_000
MAX_TOTAL_INDEX_BYTES = 64_000_000
PROFILE = "multi_graph_global_bm25_v1"
_SHA = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}\.sqlite3")


def _reserved_name(name: str) -> bool:
    return name.split(".")[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(10)),
        *(f"LPT{i}" for i in range(10)),
    }


def _manifest(path: Path, expected_sha256: str) -> list[dict[str, str]]:
    if not isinstance(expected_sha256, str) or not _SHA.fullmatch(expected_sha256):
        raise _invalid("require exact manifest SHA-256")
    if path.is_symlink() or not path.is_file():
        raise _invalid("manifest must be a regular non-symlink file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise _invalid("manifest size or SHA-256 mismatch")
    data = json.loads(raw, object_pairs_hook=_unique_pairs)
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "graphs"}
        or type(data["version"]) is not int
        or data["version"] not in (1, 2)
        or not isinstance(data["graphs"], list)
        or not 2 <= len(data["graphs"]) <= MAX_GRAPHS
    ):
        raise _invalid("require 2..8 explicitly selected graph artifacts")
    rows = data["graphs"]
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row)
            != (
                {"file", "graph_sha256"}
                if data["version"] == 1
                else {"file", "graph_sha256", "vector_file", "vector_sha256"}
            )
            or not isinstance(row["file"], str)
            or not _NAME.fullmatch(row["file"])
            or _reserved_name(row["file"])
            or not isinstance(row["graph_sha256"], str)
            or not _SHA.fullmatch(row["graph_sha256"])
        ):
            raise _invalid("invalid graph artifact name or digest")
        if data["version"] == 2 and (
            not isinstance(row["vector_file"], str)
            or not _NAME.fullmatch(row["vector_file"].removesuffix(".json") + ".sqlite3")
            or not row["vector_file"].endswith(".json")
            or _reserved_name(row["vector_file"])
            or not isinstance(row["vector_sha256"], str)
            or not _SHA.fullmatch(row["vector_sha256"])
        ):
            raise _invalid("invalid vector artifact name or digest")
    if data["version"] == 2 and (
        len({r["vector_file"].lower() for r in rows}) != len(rows)
        or len({r["vector_sha256"] for r in rows}) != len(rows)
    ):
        raise _invalid("duplicate vector artifact")
    if len({r["file"].lower() for r in rows}) != len(rows) or len(
        {r["graph_sha256"] for r in rows}
    ) != len(rows):
        raise _invalid("duplicate graph artifact or snapshot")
    return sorted(rows, key=lambda row: row["graph_sha256"])


def search_graphs(
    manifest: Path,
    query: str,
    *,
    manifest_sha256: str,
    source_db: Path | None = None,
    limit: int = 10,
    strict: bool = False,
    model: str | None = None,
    port: int | None = None,
    hybrid: bool = False,
    ann_candidates: int | None = None,
    ann_index: Path | None = None,
    ann_index_sha256: str | None = None,
    _ann_build: tuple[Path, bool, str | None] | None = None,
) -> dict[str, Any]:
    """Rebuild a transient global corpus from verified snapshots, not FTS postings."""
    _text(query, 400)
    if model is None and (port is not None or hybrid):
        raise _invalid("semantic port or hybrid search requires an explicit embedding model")
    if type(limit) is not int or not 1 <= limit <= MAX_HITS:
        raise _invalid("invalid multi-graph result limit")
    if ann_candidates is not None and (
        model is None
        or hybrid
        or type(ann_candidates) is not int
        or not limit <= ann_candidates <= MAX_CACHED_TOTAL
    ):
        raise _invalid("ANN requires explicit model, cosine only and candidates >= limit")
    if (ann_index is None) != (ann_index_sha256 is None) or (
        ann_index is not None and ann_candidates is None
    ):
        raise _invalid("ANN index requires candidate budget, path and exact SHA-256")
    if _ann_build is not None and (
        model is None or hybrid or ann_candidates is not None or ann_index is not None
    ):
        raise _invalid("ANN build requires an explicit model and no search options")
    terms = sorted(set(_tokens(query)))
    if not terms:
        raise _invalid("knowledge query contains no searchable tokens")
    match = " OR ".join('"' + term + '"' for term in terms)
    try:
        entries = _manifest(manifest, manifest_sha256)
        cached = "vector_file" in entries[0]
        if (ann_candidates is not None or _ann_build is not None) and not cached:
            raise _invalid("ANN requires a verified vector manifest")
        if cached and model is None:
            raise _invalid("vector manifest requires explicit embedding model")
        root = manifest.resolve().parent
        snapshots: dict[str, dict[str, Any]] = {}
        documents: list[tuple[str, str, str]] = []
        graph_rows = []
        cumulative_bytes = 0
        paths: list[Path] = []
        for entry in entries:
            path = root / entry["file"]
            digest = entry["graph_sha256"]
            if path.is_symlink() or not path.is_file() or path.resolve().parent != root:
                raise _invalid("graph artifact must be a regular file beside manifest")
            if any(os.path.samefile(path, previous) for previous in paths):
                raise _invalid("duplicate graph artifact file identity")
            paths.append(path)
            size = path.stat().st_size
            cumulative_bytes += size
            if size > MAX_INDEX_BYTES or cumulative_bytes > MAX_TOTAL_INDEX_BYTES:
                raise _invalid("multi-graph index byte budget exceeded")
            if any(os.path.lexists(p) for p in _sidecars(path)):
                raise _invalid("graph artifact must not have SQLite sidecars")
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("PRAGMA trusted_schema=OFF")
                snapshot = _read_snapshot(conn, digest)
            data = snapshot["data"]
            nodes = {n["id"]: n for n in data["nodes"]}
            if source_db is not None:
                current = inspect_evidence_graph(
                    source_db,
                    data["previous_run"]["id"],
                    data["current_run"]["id"],
                    nodes[data["root"]]["url"],
                    depth=data["depth"],
                    limit=data["page_limit"],
                )
                if fingerprint(_snapshot(current)) != digest:
                    raise _invalid("multi-graph source changed; rebuild selected artifact")
            docs = _documents(snapshot)
            if len(documents) + len(docs) > MAX_TOTAL_NODES:
                raise _invalid("multi-graph node budget exceeded")
            documents.extend((digest, ident, text) for ident, text in docs)
            snapshots[digest] = snapshot
            graph_rows.append(
                {
                    "graph_sha256": digest,
                    "source_state": "matched" if source_db is not None else "unverified",
                    "source_truncated": snapshot["truncated"],
                    "node_count": len(docs),
                    "previous_run": data["previous_run"],
                    "current_run": data["current_run"],
                }
            )

        semantic_docs: list[dict[str, Any]] = []
        cache_groups: list[tuple[list[dict[str, Any]], list[list[float]]]] = []
        cache_dimensions: int | None = None
        cache_bytes = 0
        if model is not None:
            if len(documents) > (MAX_CACHED_TOTAL if cached else MAX_SEMANTIC_TOTAL):
                raise _invalid("multi-graph semantic search exceeds node budget")
            for entry in entries:
                digest = entry["graph_sha256"]
                semantic_group = _semantic_documents(
                    snapshots[digest], max_nodes=MAX_CACHED_NODES if cached else None
                )
                scoped = [
                    {"id": digest + ":" + doc["id"], "text": doc["text"]} for doc in semantic_group
                ]
                semantic_docs.extend(scoped)
                if cached:
                    path = root / entry["vector_file"]
                    if path.is_symlink() or not path.is_file() or path.resolve().parent != root:
                        raise _invalid("vector artifact must be a regular file beside manifest")
                    if any(os.path.samefile(path, previous) for previous in paths):
                        raise _invalid("duplicate vector file identity")
                    paths.append(path)
                    cache_bytes += path.stat().st_size
                    if cache_bytes > MAX_CACHE_TOTAL_BYTES:
                        raise _invalid("aggregate vector byte budget exceeded")
                    vectors, dim = load_verified_vectors(
                        path,
                        expected_vector_sha256=entry["vector_sha256"],
                        graph_sha256=digest,
                        docs=semantic_group,
                        model=model,
                        port=port if port is not None else 1234,
                    )
                    if cache_dimensions is not None and cache_dimensions != dim:
                        raise _invalid("mixed cache dimensions")
                    cache_dimensions = dim
                    cache_groups.append((scoped, vectors))
        ann_rows = (
            [
                (doc["id"], vector)
                for scoped_docs, vectors in cache_groups
                for doc, vector in zip(scoped_docs, vectors, strict=True)
            ]
            if ann_candidates is not None or _ann_build is not None
            else []
        )
        signatures = None
        if _ann_build is not None:
            output, allow_write, expected_sha = _ann_build
            if strict and any(g["source_truncated"] for g in graph_rows):
                raise _invalid("strict ANN build requires complete selected graphs")
            assert model is not None
            receipt = build_sketch(
                manifest,
                output,
                manifest_sha256,
                model,
                ann_rows,
                allow_write=allow_write,
                expected_sha=expected_sha,
            )
            return partial(
                receipt,
                meta={
                    "total": len(ann_rows),
                    "request_count": 0,
                    "truncated": any(g["source_truncated"] for g in graph_rows),
                },
                limitations=[
                    "Offline deterministic signatures of verified vector bytes; no model calls.",
                    "Retain the preview digest from a trusted build; hash is not authentication.",
                    "Source currentness is optional; no SEO relevance or speed promotion.",
                ],
                strict=strict,
            )
        if ann_index is not None:
            assert model is not None and ann_index_sha256 is not None
            if any(os.path.samefile(ann_index, prior) for prior in paths if ann_index.is_file()):
                raise _invalid("ANN artifact aliases another input file")
            signatures = load_sketch(
                manifest, ann_index, ann_index_sha256, manifest_sha256, model, ann_rows
            )
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(
                "CREATE VIRTUAL TABLE corpus USING fts5(graph UNINDEXED, "
                "node_id UNINDEXED, body, tokenize='unicode61 remove_diacritics 2')"
            )
            conn.executemany("INSERT INTO corpus VALUES (?,?,?)", documents)
            total = conn.execute(
                "SELECT count(*) FROM corpus WHERE corpus MATCH ?", (match,)
            ).fetchone()[0]
            ranking = conn.execute(
                "SELECT graph,node_id FROM corpus WHERE corpus MATCH ? "
                "ORDER BY bm25(corpus),graph,node_id LIMIT ?",
                (match, len(documents) if hybrid else limit),
            ).fetchall()
        requests = 0
        extra: dict[str, Any] = {}
        if model is not None:
            if cached:
                # All graph and vector bytes validated before the first model call.
                observed, requests, dimensions = _encode_inputs(
                    [group[0][0]["text"] for group in cache_groups] + [query],
                    model,
                    port if port is not None else 1234,
                )
                if dimensions != cache_dimensions:
                    raise _invalid("cached vector dimensions differ from live model")
                q = observed[-1]
                scores: list[tuple[float, str]] = []
                for probe, (scoped_docs, vectors) in zip(observed[:-1], cache_groups, strict=True):
                    if (
                        sum(a * b for a, b in zip(probe, vectors[0], strict=True))
                        < MIN_PROBE_COSINE
                    ):
                        raise _invalid("multi-graph vector compatibility probe failed")
                    if ann_candidates is None:
                        scores.extend(
                            (sum(a * b for a, b in zip(q, vector, strict=True)), doc["id"])
                            for doc, vector in zip(scoped_docs, vectors, strict=True)
                        )
                if ann_candidates is not None:
                    ranked = SignSketchIndex(ann_rows, signatures=signatures).rank(
                        q, ann_candidates
                    )
                else:
                    ranked = [ident for _, ident in sorted(scores, key=lambda x: (-x[0], x[1]))]
            else:
                embedded, requests, dimensions = _embedding(
                    semantic_docs,
                    [{"id": "query", "text": query}],
                    model,
                    port if port is not None else 1234,
                    len(semantic_docs),
                )
                ranked = embedded["query"]
            expected = (
                min(ann_candidates, len(semantic_docs))
                if ann_candidates is not None
                else len(semantic_docs)
            )
            if (
                len(ranked) != expected
                or len(set(ranked)) != expected
                or not set(ranked).issubset({d["id"] for d in semantic_docs})
            ):
                raise _invalid("invalid multi-graph semantic ranking")
            ranked = (
                _rrf([g + ":" + n for g, n in ranking], ranked, limit) if hybrid else ranked[:limit]
            )
            ranking = [tuple(x.split(":", 1)) for x in ranked]
            total = len(semantic_docs)
            extra = {
                "ranking_profile": (
                    "multi_graph_sign_sketch_ann_v1"
                    if ann_candidates is not None
                    else "multi_graph_rrf_k60_v1"
                    if hybrid
                    else "multi_graph_cosine_v1"
                ),
                **(
                    {
                        "ann": {
                            "candidate_budget": ann_candidates,
                            "exact_scores": expected,
                            "approximate": expected < len(semantic_docs),
                            "persistent_index": signatures is not None,
                            **(
                                {"artifact_sha256": ann_index_sha256}
                                if signatures is not None
                                else {}
                            ),
                        }
                    }
                    if ann_candidates is not None
                    else {}
                ),
                "embedding_model": model,
                "embedding_dimensions": dimensions,
                "model_promotion_authorized": False,
                **(
                    {
                        "vector_cache": "verified",
                        "compatibility_probes": len(cache_groups),
                        "vector_bytes": cache_bytes,
                    }
                    if cached
                    else {}
                ),
            }
        hits = []
        omitted = 0
        for digest, ident in ranking:
            data = snapshots[digest]["data"]
            node = next(n for n in data["nodes"] if n["id"] == ident)
            edges = [e for e in data["edges"] if ident in (e["source"], e["target"])]
            omitted += max(0, len(edges) - MAX_HIT_EDGES)
            hits.append(
                {
                    "graph_sha256": digest,
                    "node": node,
                    "edges": edges[:MAX_HIT_EDGES],
                    "incident_edge_count": len(edges),
                }
            )
        return partial(
            {
                "profile": PROFILE,
                "manifest_sha256": manifest_sha256,
                "graphs": graph_rows,
                "candidate_nodes": len(documents),
                "hits": hits,
                "omitted_incident_edges": omitted,
                "site_wide_complete": False,
                "execution_authorized": False,
                **extra,
            },
            meta={
                "total": total,
                "truncated": bool(
                    total > len(hits) or omitted or any(g["source_truncated"] for g in graph_rows)
                ),
                "request_count": requests,
                "data_age_days": None,
            },
            limitations=[
                "One transient global BM25 corpus of verified selected snapshots; no disk writes.",
                "Repeated node IDs across different graphs remain separate historical evidence.",
                "No edge merging, site-wide coverage or causal inference.",
                "Source checks are optional and sequential, not a simultaneous database snapshot.",
                *(
                    [
                        "Explicit loopback embedding of typed fields, URL paths and query text.",
                        "URL query/authority/fragment omitted; paths may be sensitive.",
                        "Global cosine or fixed equal-weight RRF; no cloud fallback.",
                        *(
                            [
                                "Experimental sign-sketch shortlist and exact cosine rerank.",
                                "No recall or speed guarantee; verified cache reads required.",
                                *(
                                    ["Trusted digest binds signatures; no recomputation."]
                                    if signatures is not None
                                    else ["Transient signatures rebuilt per call."]
                                ),
                            ]
                            if ann_candidates is not None
                            else []
                        ),
                        *(
                            ["One live probe per graph is not model revision attestation."]
                            if cached
                            else ["All documents encoded live; no vector cache."]
                        ),
                        "Semantic relevance does not establish evidence correctness or causality.",
                    ]
                    if model is not None
                    else [
                        "Local URL text may contain sensitive query parameters; no network calls."
                    ]
                ),
            ],
            strict=strict,
        )
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        StopIteration,
    ) as exc:
        raise _error() from exc
