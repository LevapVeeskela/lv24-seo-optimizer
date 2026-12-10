"""Explicit immutable FTS5 artifact of one bounded typed evidence graph."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.evidence_graph import inspect_evidence_graph
from lv24_seo.analysis.page_policy import encoded, fingerprint
from lv24_seo.analysis.retrieval import _embedding, _rrf, _text, _tokens
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import CONFIRM_REQUIRED, UPSTREAM_UNAVAILABLE, WRITE_DISABLED, SeoError

MAX_SNAPSHOT_BYTES = 4_000_000
MAX_INDEX_BYTES = 32_000_000
MAX_NODES = 1024
MAX_EDGES = 4096
MAX_HITS = 20
MAX_HIT_EDGES = 20
MAX_SEMANTIC_NODES = 64
MAX_CACHED_NODES = 256
PROFILE = "typed_knowledge_index_v1"
_SIDECARS = ("-wal", "-shm", "-journal")


def _sidecars(path: Path) -> list[Path]:
    return [Path(str(path) + suffix) for suffix in _SIDECARS]


def _destination(db: Path, index: Path) -> Path:
    destination = index.resolve()
    source = db.resolve()
    reserved = {source, *[p.resolve() for p in _sidecars(source)]}
    if destination in reserved:
        raise _invalid("knowledge index cannot be a source database or its SQLite sidecar")
    if os.path.lexists(index) or any(os.path.lexists(p) for p in _sidecars(destination)):
        raise _invalid("knowledge index destination or sidecar already exists")
    return destination


def _snapshot(graph: dict[str, Any]) -> dict[str, Any]:
    return {"data": graph["data"], "truncated": graph["meta"]["truncated"]}


def _documents(snapshot: dict[str, Any]) -> list[tuple[str, str]]:
    nodes = snapshot["data"]["nodes"]
    edges = snapshot["data"]["edges"]
    if (
        snapshot["data"]["profile"] != "typed_crawl_evidence_graph_v1"
        or type(snapshot["truncated"]) is not bool
        or not 1 <= len(nodes) <= MAX_NODES
        or len(edges) > MAX_EDGES
    ):
        raise _invalid("invalid knowledge graph snapshot bounds")
    identifiers = {n["id"] for n in nodes}
    if len(identifiers) != len(nodes) or any(
        e["source"] not in identifiers or e["target"] not in identifiers for e in edges
    ):
        raise _invalid("invalid knowledge graph identities")
    documents = []
    for node in nodes:
        # Fixed typed fields only; no task payload or HTML. URLs are local sensitive data.
        text = (
            " ".join(
                str(node.get(key, "") or "")
                for key in (
                    "type",
                    "url",
                    "rule_id",
                    "pairwise_state",
                    "current_state",
                    "task_kind",
                )
            )
            .replace("-", " ")
            .replace("_", " ")
        )
        documents.append((node["id"], " ".join(_tokens(text))))
    return sorted(documents)


def _error() -> SeoError:
    return SeoError(
        code=UPSTREAM_UNAVAILABLE,
        message="cannot create or read valid knowledge index artifact",
        next_action="check FTS5, artifact integrity and filesystem support; rebuild if needed",
    )


def build_knowledge_index(
    db: Path,
    previous_id: int,
    current_id: int,
    url: str,
    *,
    index: Path,
    depth: int = 1,
    page_limit: int = 30,
    allow_write: bool = False,
    expected_sha256: str | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    if expected_sha256 is not None and not allow_write:
        raise SeoError(code=WRITE_DISABLED, message="index creation requires --allow-write")
    if allow_write and expected_sha256 is None:
        raise SeoError(code=CONFIRM_REQUIRED, message="index creation requires exact graph SHA-256")
    destination = _destination(db, index)
    graph = inspect_evidence_graph(db, previous_id, current_id, url, depth=depth, limit=page_limit)
    snapshot = _snapshot(graph)
    raw = encoded(snapshot)
    digest = fingerprint(snapshot)
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise _invalid("knowledge snapshot exceeds byte limit")
    docs = _documents(snapshot)
    created = False
    if allow_write:
        if digest != expected_sha256:
            raise SeoError(code=CONFIRM_REQUIRED, message="graph changed; preview index again")
        if strict and snapshot["truncated"]:
            raise _invalid("strict index creation requires complete selected graph")
        if not destination.parent.is_dir():
            raise _invalid("knowledge index parent directory must exist")
        try:
            # Build completely off-path, then publish using a no-overwrite hard link.
            with tempfile.TemporaryDirectory(prefix=".lv24-index-", dir=destination.parent) as temp:
                staged = Path(temp) / "index.sqlite3"
                with closing(sqlite3.connect(staged)) as conn:
                    conn.execute(
                        "CREATE TABLE snapshot(profile TEXT NOT NULL, sha256 TEXT NOT NULL,"
                        " payload BLOB NOT NULL)"
                    )
                    conn.execute(
                        "CREATE VIRTUAL TABLE search USING fts5(node_id UNINDEXED, body,"
                        " tokenize='unicode61 remove_diacritics 2')"
                    )
                    conn.execute("INSERT INTO snapshot VALUES (?,?,?)", (PROFILE, digest, raw))
                    conn.executemany("INSERT INTO search(node_id,body) VALUES (?,?)", docs)
                    conn.commit()
                    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise _invalid("new index integrity check failed")
                if staged.stat().st_size > MAX_INDEX_BYTES:
                    raise _invalid("knowledge index exceeds byte limit")
                if os.name != "nt":
                    staged.chmod(0o600)
                if _destination(db, index) != destination:
                    raise _invalid("knowledge index destination changed during creation")
                os.link(staged, destination)
                created = True
        except (sqlite3.Error, OSError) as exc:
            raise _error() from exc
    return partial(
        {
            "profile": PROFILE,
            "graph_sha256": digest,
            "created": created,
            "node_count": len(docs),
            "edge_count": len(snapshot["data"]["edges"]),
            "source_truncated": snapshot["truncated"],
            "execution_authorized": False,
        },
        meta={
            "total": len(docs),
            "truncated": snapshot["truncated"],
            "request_count": 0,
            "data_age_days": None,
        },
        limitations=[
            "Separate derived artifact of one explicit graph, never a site-wide index.",
            "Preview read-only; confirmed create never overwrites an existing destination.",
            "Source database unchanged; local URLs may contain sensitive query parameters.",
            "Artifact records historical state; source can change after the snapshot.",
        ],
        strict=strict,
    )


def _read_snapshot(conn: sqlite3.Connection, expected_sha256: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT profile,sha256,CASE WHEN length(payload)<=? THEN payload END FROM snapshot LIMIT 2",
        (MAX_SNAPSHOT_BYTES,),
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != PROFILE or rows[0][1] != expected_sha256:
        raise _invalid("knowledge index identity or expected SHA-256 mismatch")
    raw = rows[0][2]
    if not isinstance(raw, bytes):
        raise _invalid("knowledge snapshot exceeds byte limit or invalid type")
    snapshot = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(snapshot, dict):
        raise _invalid("invalid knowledge snapshot shape")
    if fingerprint(snapshot) != expected_sha256 or raw != encoded(snapshot):
        raise _invalid("knowledge snapshot fingerprint mismatch")
    docs = _documents(snapshot)
    # Verify indexed content against the canonical snapshot, not internal FTS postings.
    observed = conn.execute(
        "SELECT node_id,body FROM search ORDER BY node_id LIMIT ?", (MAX_NODES + 1,)
    ).fetchall()
    if observed != docs:
        raise _invalid("knowledge index content differs from snapshot")
    return snapshot


def _semantic_documents(
    snapshot: dict[str, Any], *, max_nodes: int | None = None
) -> list[dict[str, Any]]:
    nodes = snapshot["data"]["nodes"]
    limit = MAX_SEMANTIC_NODES if max_nodes is None else max_nodes
    if not 1 <= len(nodes) <= limit:
        raise _invalid(
            f"semantic knowledge search requires 1..{limit} nodes; select a smaller graph"
        )
    docs = []
    for node in sorted(nodes, key=lambda n: n["id"]):
        # Never pass URL authority, query, fragment, raw HTML or task payload.
        path = urlsplit(node.get("url") or "").path
        fields = [
            str(node.get(key, "") or "")
            for key in ("type", "rule_id", "pairwise_state", "current_state", "task_kind")
        ]
        text = " ".join(_tokens(" ".join([*fields, path]).replace("-", " ")))[:1600]
        docs.append({"id": node["id"], "text": text or "node"})
    return docs


def search_knowledge_index(
    index: Path,
    query: str,
    *,
    expected_sha256: str,
    source_db: Path | None = None,
    limit: int = 10,
    strict: bool = False,
    model: str | None = None,
    port: int | None = None,
    hybrid: bool = False,
    vector_cache: Path | None = None,
    vector_sha256: str | None = None,
) -> dict[str, Any]:
    if (
        not isinstance(query, str)
        or not 1 <= len(query) <= 400
        or type(limit) is not int
        or not 1 <= limit <= MAX_HITS
        or not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(c not in "0123456789abcdef" for c in expected_sha256)
    ):
        raise _invalid("invalid knowledge search selection")
    if model is None and (port is not None or hybrid):
        raise _invalid("semantic port or hybrid search requires an explicit embedding model")
    if (vector_cache is None) != (vector_sha256 is None) or (
        vector_cache is not None and model is None
    ):
        raise _invalid("vector cache requires exact cache SHA-256 and explicit model")
    if model is not None:
        _text(query, 400)
    terms = sorted(set(_tokens(query)))
    if not terms:
        raise _invalid("knowledge query contains no searchable tokens")
    match = " OR ".join('"' + term + '"' for term in terms)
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
            snapshot = _read_snapshot(conn, expected_sha256)
            data = snapshot["data"]
            nodes = {n["id"]: n for n in data["nodes"]}
            lexical: list[str] = []
            total = 0
            if model is None or hybrid:
                total = conn.execute(
                    "SELECT count(*) FROM search WHERE search MATCH ?", (match,)
                ).fetchone()[0]
                lexical = [
                    r[0]
                    for r in conn.execute(
                        "SELECT node_id FROM search WHERE search MATCH ? "
                        "ORDER BY bm25(search),node_id LIMIT ?",
                        (match, len(nodes) if hybrid else limit),
                    )
                ]
                if len(set(lexical)) != len(lexical) or any(x not in nodes for x in lexical):
                    raise _invalid("invalid knowledge index ranking")
        source_state = "unverified"
        if source_db is not None:
            current = inspect_evidence_graph(
                source_db,
                data["previous_run"]["id"],
                data["current_run"]["id"],
                nodes[data["root"]]["url"],
                depth=data["depth"],
                limit=data["page_limit"],
            )
            if fingerprint(_snapshot(current)) != expected_sha256:
                raise _invalid("knowledge index source graph changed; rebuild artifact")
            source_state = "matched"
        requests = 0
        embedding_metadata: dict[str, Any] = {}
        ranking = lexical
        if model is not None:
            docs = _semantic_documents(
                snapshot, max_nodes=MAX_CACHED_NODES if vector_cache is not None else None
            )
            if vector_cache is not None and vector_sha256 is not None:
                from lv24_seo.analysis.knowledge_vectors import cached_rank

                semantic, requests, dimensions = cached_rank(
                    vector_cache,
                    expected_vector_sha256=vector_sha256,
                    graph_sha256=expected_sha256,
                    docs=docs,
                    query=query,
                    model=model,
                    port=port if port is not None else 1234,
                )
            else:
                embedded, requests, dimensions = _embedding(
                    docs,
                    [{"id": "query", "text": query}],
                    model,
                    port if port is not None else 1234,
                    len(docs),
                )
                semantic = embedded["query"]
            if len(semantic) != len(nodes) or set(semantic) != set(nodes):
                raise _invalid("invalid semantic knowledge ranking")
            total = len(nodes)
            ranking = _rrf(lexical, semantic, limit) if hybrid else semantic[:limit]
            embedding_metadata = {
                "ranking_profile": "knowledge_rrf_k60_v1" if hybrid else "knowledge_cosine_v1",
                "embedding_model": model,
                "embedding_dimensions": dimensions,
                "model_promotion_authorized": False,
                **(
                    {"vector_sha256": vector_sha256, "compatibility_probe": "passed"}
                    if vector_cache is not None
                    else {}
                ),
            }
        hits = []
        omitted_edges = 0
        for ident in ranking:
            edges = [e for e in data["edges"] if ident in (e["source"], e["target"])]
            omitted_edges += max(0, len(edges) - MAX_HIT_EDGES)
            hits.append(
                {
                    "node": nodes[ident],
                    "edges": edges[:MAX_HIT_EDGES],
                    "incident_edge_count": len(edges),
                }
            )
        return partial(
            {
                "profile": PROFILE,
                "graph_sha256": expected_sha256,
                "source_state": source_state,
                "source_truncated": snapshot["truncated"],
                "previous_run": data["previous_run"],
                "current_run": data["current_run"],
                "hits": hits,
                "omitted_incident_edges": omitted_edges,
                "site_wide_complete": False,
                **embedding_metadata,
            },
            meta={
                "total": total,
                "truncated": bool(snapshot["truncated"] or total > len(hits) or omitted_edges),
                "request_count": requests,
                "data_age_days": None,
            },
            limitations=[
                (
                    (
                        "Read-only cached semantic search of one immutable graph."
                        if vector_cache is not None
                        else "Read-only on-demand semantic search of one immutable graph."
                    )
                    if model is not None
                    else "Read-only lexical search of one immutable graph, not semantic ranking."
                ),
                "Hash and stored text checked; internal FTS postings are not attested.",
                "Source match verifies the selected graph at read time, not live website state.",
                "Without source verification currentness is unknown; no cross-graph search.",
                *(
                    [
                        "Explicit loopback model receives typed fields, URL paths and query text.",
                        "URL query parameters omitted; paths and caller query may be sensitive.",
                        (
                            "Cache hash checked; one probe is not revision attestation."
                            if vector_cache is not None
                            else "No persistent vectors, attestation, cloud fallback or writes."
                        ),
                        *(
                            ["No cloud fallback or writes; query and one probe encoded live."]
                            if vector_cache is not None
                            else []
                        ),
                        "Hybrid RRF is experimental; semantic relevance is not causal evidence.",
                    ]
                    if model is not None
                    else [
                        "Local URLs may contain sensitive query parameters; "
                        "no external calls or writes."
                    ]
                ),
            ],
            strict=strict,
        )
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        raise _error() from exc
