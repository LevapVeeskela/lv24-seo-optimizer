"""Explicit immutable normalized vector sidecar bound to a verified graph."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.knowledge_index import (
    MAX_CACHED_NODES,
    MAX_INDEX_BYTES,
    MAX_SEMANTIC_NODES,
    _destination,
    _error,
    _read_snapshot,
    _semantic_documents,
    _sidecars,
)
from lv24_seo.analysis.page_policy import encoded, fingerprint
from lv24_seo.analysis.retrieval import _encode_inputs
from lv24_seo.core.envelope import partial

PROFILE = "knowledge_vectors_v1"
MAX_VECTOR_BYTES = 8_000_000
MIN_PROBE_COSINE = 0.99999


def _byte_budget(nodes: int) -> int:
    return min(MAX_VECTOR_BYTES, 2_000_000 * ((nodes + 63) // 64))


def _validate_model(model: str, port: int) -> None:
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 128
        or any(ord(c) < 32 for c in model)
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise _invalid("invalid local model or port")


def _sha(value: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise _invalid("require exact lowercase SHA-256")


def build_vectors(
    index: Path,
    output: Path,
    *,
    graph_sha256: str,
    model: str,
    port: int = 1234,
    allow_write: bool = False,
    strict: bool = False,
    max_nodes: int = MAX_SEMANTIC_NODES,
) -> dict[str, Any]:
    """Preview is offline; explicit create encodes one verified immutable graph."""
    _sha(graph_sha256)
    _validate_model(model, port)
    if type(max_nodes) is not int or not 1 <= max_nodes <= MAX_CACHED_NODES:
        raise _invalid("vector build max nodes must be 1..256")
    dest = _destination(index, output)
    try:
        if not index.is_file() or index.stat().st_size > MAX_INDEX_BYTES:
            raise _invalid("knowledge index unavailable or exceeds byte limit")
        resolved = index.resolve()
        if any(os.path.lexists(p) for p in _sidecars(resolved)):
            raise _invalid("knowledge index must be immutable without SQLite sidecars")
        with closing(
            sqlite3.connect(resolved.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=3.0)
        ) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            snapshot = _read_snapshot(conn, graph_sha256)
        docs = _semantic_documents(snapshot, max_nodes=max_nodes)
        requests = 0
        digest = None
        dimensions = None
        if allow_write:
            if strict and snapshot["truncated"]:
                raise _invalid("strict vector creation requires complete selected graph")
            if not dest.parent.is_dir():
                raise _invalid("vector destination parent directory must exist")
            vectors, requests, dimensions = _encode_inputs([r["text"] for r in docs], model, port)
            payload = {
                "profile": PROFILE,
                "graph_sha256": graph_sha256,
                "documents_sha256": fingerprint(docs),
                "model": model,
                "dimensions": dimensions,
                "ids": [r["id"] for r in docs],
                "vectors": vectors,
            }
            raw = encoded(payload)
            if len(raw) > _byte_budget(len(docs)):
                raise _invalid("vector artifact exceeds byte limit")
            digest = hashlib.sha256(raw).hexdigest()
            with tempfile.TemporaryDirectory(prefix=".lv24-vectors-", dir=dest.parent) as temp:
                staged = Path(temp) / "vectors.json"
                staged.write_bytes(raw)
                if os.name != "nt":
                    staged.chmod(0o600)
                if _destination(index, output) != dest:
                    raise _invalid("vector destination changed during creation")
                os.link(staged, dest)
        return partial(
            {
                "profile": PROFILE,
                "graph_sha256": graph_sha256,
                "documents_sha256": fingerprint(docs),
                "model": model,
                "dimensions": dimensions,
                "node_count": len(docs),
                **({"max_nodes": max_nodes} if max_nodes != MAX_SEMANTIC_NODES else {}),
                "created": allow_write,
                "vector_sha256": digest,
                "model_promotion_authorized": False,
            },
            meta={
                "total": len(docs),
                "truncated": snapshot["truncated"],
                "request_count": requests,
                "data_age_days": None,
            },
            limitations=[
                "Preview makes no model calls; confirmed create never overwrites a file.",
                "One selected immutable graph; source currentness not verified by creation.",
                "Local URL paths may be sensitive; vectors are derived sensitive data.",
                "Model alias is not revision attestation; retain exact vector SHA-256.",
            ],
            strict=strict,
        )
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise _error() from exc


def load_verified_vectors(
    path: Path,
    *,
    expected_vector_sha256: str,
    graph_sha256: str,
    docs: list[dict[str, Any]],
    model: str,
    port: int,
) -> tuple[list[list[float]], int]:
    """Validate canonical cache bytes without invoking a model."""
    _sha(expected_vector_sha256)
    _validate_model(model, port)
    if not 1 <= len(docs) <= MAX_CACHED_NODES:
        raise _invalid("cached vector search requires 1..256 nodes")
    budget = _byte_budget(len(docs))
    try:
        if path.is_symlink() or not path.is_file():
            raise _invalid("vector artifact must be a regular file")
        with path.open("rb") as stream:
            raw = stream.read(budget + 1)
        if len(raw) > budget or hashlib.sha256(raw).hexdigest() != expected_vector_sha256:
            raise _invalid("vector artifact size or SHA-256 mismatch")
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
        ids = [r["id"] for r in docs]
        if (
            not isinstance(data, dict)
            or set(data)
            != {
                "profile",
                "graph_sha256",
                "documents_sha256",
                "model",
                "dimensions",
                "ids",
                "vectors",
            }
            or raw != encoded(data)
            or data["profile"] != PROFILE
            or data["graph_sha256"] != graph_sha256
            or data["documents_sha256"] != fingerprint(docs)
            or data["model"] != model
            or data["ids"] != ids
            or type(data["dimensions"]) is not int
            or not 2 <= data["dimensions"] <= 1024
            or not isinstance(data["vectors"], list)
            or len(data["vectors"]) != len(ids)
        ):
            raise _invalid("vector artifact graph, model or document identity mismatch")
        dimensions = data["dimensions"]
        vectors = data["vectors"]
        for vector in vectors:
            if (
                not isinstance(vector, list)
                or len(vector) != dimensions
                or any(
                    type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1
                    for v in vector
                )
                or abs(math.fsum(v * v for v in vector) - 1.0) > 1e-8
            ):
                raise _invalid("invalid normalized vector artifact")
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise _error() from exc
    return vectors, dimensions


def cached_rank(
    path: Path,
    *,
    expected_vector_sha256: str,
    graph_sha256: str,
    docs: list[dict[str, Any]],
    query: str,
    model: str,
    port: int,
) -> tuple[list[str], int, int]:
    """Validate all bytes before inference; re-encode one compatibility probe and query."""
    vectors, dimensions = load_verified_vectors(
        path,
        expected_vector_sha256=expected_vector_sha256,
        graph_sha256=graph_sha256,
        docs=docs,
        model=model,
        port=port,
    )
    ids = [r["id"] for r in docs]
    observed, requests, actual_dimensions = _encode_inputs([docs[0]["text"], query], model, port)
    if actual_dimensions != dimensions:
        raise _invalid("cached vector dimensions differ from live model")
    probe, q = observed
    cosine = sum(a * b for a, b in zip(probe, vectors[0], strict=True))
    if cosine < MIN_PROBE_COSINE:
        raise _invalid("cached vector compatibility probe failed; rebuild with selected model")
    scores = [
        (sum(a * b for a, b in zip(q, vector, strict=True)), ident)
        for ident, vector in zip(ids, vectors, strict=True)
    ]
    return [ident for _, ident in sorted(scores, key=lambda x: (-x[0], x[1]))], requests, dimensions
