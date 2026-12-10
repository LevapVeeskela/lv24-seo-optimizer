"""Hermetic retrieval evaluation on an explicitly labelled local corpus."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from statistics import mean
from typing import Any

from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.topics import _encode_batch, _encoder_error, _local_client
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import UPSTREAM_UNAVAILABLE, SeoError

MAX_BYTES = 500_000
MAX_DOCS = 48
MAX_QUERIES = 32
MAX_TEXT = 1600
MAX_K = 10
BATCH = 8
DEADLINE = 120
_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
GROUPS = ("exact", "paraphrase", "multilingual")


def _text(value: object, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or not value.strip()
        or any(ord(c) < 32 and c not in "\t\r\n" for c in value)
    ):
        raise _invalid("invalid retrieval text")
    return value


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise _invalid("invalid retrieval identifier")
    return value


def load_retrieval_manifest(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("retrieval manifest exceeds byte limit")
    try:
        m = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(m, dict)
            or set(m) != {"version", "documents", "queries"}
            or type(m["version"]) is not int
            or m["version"] != 1
        ):
            raise ValueError("manifest")
        docs, queries = m["documents"], m["queries"]
        if (
            not isinstance(docs, list)
            or not 2 <= len(docs) <= MAX_DOCS
            or not isinstance(queries, list)
            or not 1 <= len(queries) <= MAX_QUERIES
        ):
            raise ValueError("size")
        doc_ids = set()
        query_ids = set()
        for row in docs:
            if not isinstance(row, dict) or set(row) != {"id", "text"}:
                raise ValueError("doc")
            ident = _identifier(row["id"])
            if ident in doc_ids:
                raise ValueError("duplicate document")
            doc_ids.add(ident)
            _text(row["text"], MAX_TEXT)
        for q in queries:
            if not isinstance(q, dict) or set(q) != {"id", "text", "group", "relevance"}:
                raise ValueError("query")
            ident = _identifier(q["id"])
            if ident in query_ids or q["group"] not in GROUPS:
                raise ValueError("query identity or group")
            query_ids.add(ident)
            _text(q["text"], 400)
            labels = q["relevance"]
            if (
                not isinstance(labels, dict)
                or not labels
                or not labels.keys() <= doc_ids
                or any(type(v) is not int or v not in (1, 2) for v in labels.values())
            ):
                raise ValueError("labels")
        return m
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid labelled retrieval manifest") from exc


def _tokens(text: str) -> list[str]:
    result: list[str] = []
    for word in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        if any(unicodedata.name(c, "").startswith("CJK UNIFIED") for c in word):
            result.extend(word[i : i + 2] for i in range(len(word) - 1))
            if len(word) == 1:
                result.append(word)
        else:
            result.append(word)
    return result


def _lexical(
    docs: list[dict[str, Any]], queries: list[dict[str, Any]], k: int
) -> dict[str, list[str]]:
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(
                "CREATE VIRTUAL TABLE corpus USING fts5(doc_id UNINDEXED, body, "
                "tokenize='unicode61 remove_diacritics 2')"
            )
            conn.executemany(
                "INSERT INTO corpus(doc_id,body) VALUES (?,?)",
                [(d["id"], " ".join(_tokens(d["text"]))) for d in docs],
            )
            results: dict[str, list[str]] = {}
            for q in queries:
                terms = sorted(set(_tokens(q["text"])))
                if not terms:
                    results[q["id"]] = []
                    continue
                # Only tokens from the Unicode tokenizer, never raw MATCH syntax.
                match = " OR ".join('"' + term + '"' for term in terms)
                results[q["id"]] = [
                    r[0]
                    for r in conn.execute(
                        "SELECT doc_id FROM corpus WHERE corpus MATCH ? "
                        "ORDER BY bm25(corpus), doc_id LIMIT ?",
                        (match, k),
                    )
                ]
            return results
    except sqlite3.Error as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="SQLite FTS5 retrieval unavailable"
        ) from exc


def _rrf(lexical: list[str], semantic: list[str], k: int) -> list[str]:
    """Equal-weight reciprocal rank fusion, fixed constant 60; no label tuning."""
    scores: dict[str, float] = {}
    for ranking in (lexical, semantic):
        for rank, doc_id in enumerate(dict.fromkeys(ranking), start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (60 + rank)
    return sorted(scores, key=lambda doc_id: (-scores[doc_id], doc_id))[:k]


def _metrics(ranking: list[str], labels: dict[str, int], k: int) -> dict[str, float]:
    ranks = [labels.get(doc, 0) for doc in ranking[:k]]
    relevant = sum(v > 0 for v in ranks)
    dcg = sum((2**v - 1) / math.log2(i + 2) for i, v in enumerate(ranks))
    ideal = sum(
        (2**v - 1) / math.log2(i + 2)
        for i, v in enumerate(sorted(labels.values(), reverse=True)[:k])
    )
    return {
        "recall": relevant / len(labels),
        "mrr": next((1 / (i + 1) for i, v in enumerate(ranks) if v), 0.0),
        "ndcg": dcg / ideal,
    }


def _summarize(rows: list[dict[str, Any]], method: str) -> dict[str, Any]:
    def aggregate(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "queries": len(group),
            **{
                m: mean(row[method]["metrics"][m] for row in group)
                for m in ("recall", "mrr", "ndcg")
            },
        }

    return {
        "overall": aggregate(rows),
        "groups": {
            g: aggregate([row for row in rows if row["group"] == g])
            for g in GROUPS
            if any(row["group"] == g for row in rows)
        },
    }


def _encode_inputs(inputs: list[str], model: str, port: int) -> tuple[list[list[float]], int, int]:
    if (
        not model.strip()
        or len(model) > 128
        or any(ord(c) < 32 for c in model)
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise _invalid("invalid local model or port")
    vectors = []
    deadline = time.monotonic() + DEADLINE
    dimensions = None
    requests = 0
    with _local_client() as client:
        for i in range(0, len(inputs), BATCH):
            batch = _encode_batch(client, port, model, inputs[i : i + BATCH], deadline)
            requests += 1
            for vector in batch:
                if dimensions is None:
                    dimensions = len(vector)
                if len(vector) != dimensions:
                    raise _encoder_error()
                # Rescale before norm to avoid overflow/underflow on finite inputs.
                scale = max(abs(x) for x in vector)
                scaled = [x / scale for x in vector]
                norm = math.sqrt(sum(x * x for x in scaled))
                vectors.append([x / norm for x in scaled])
    if dimensions is None or len(vectors) != len(inputs):
        raise _encoder_error()
    return vectors, requests, dimensions


def _embedding(
    docs: list[dict[str, Any]], queries: list[dict[str, Any]], model: str, port: int, k: int
) -> tuple[dict[str, list[str]], int, int]:
    vectors, requests, dimensions = _encode_inputs(
        [r["text"] for r in [*docs, *queries]], model, port
    )
    rankings = {}
    for i, q in enumerate(queries):
        query = vectors[len(docs) + i]
        scores = [
            (sum(a * b for a, b in zip(query, vector, strict=True)), doc["id"])
            for doc, vector in zip(docs, vectors[: len(docs)], strict=True)
        ]
        rankings[q["id"]] = [
            doc_id for _, doc_id in sorted(scores, key=lambda x: (-x[0], x[1]))[:k]
        ]
    return rankings, requests, dimensions


def evaluate_retrieval(
    raw: bytes,
    *,
    k: int = 5,
    model: str | None = None,
    port: int | None = None,
    hybrid: bool = False,
) -> dict[str, Any]:
    if type(k) is not int or not 1 <= k <= MAX_K:
        raise _invalid("invalid retrieval k")
    if port is not None and model is None:
        raise _invalid("embedding port requires model")
    if hybrid and model is None:
        raise _invalid("hybrid retrieval requires an explicit embedding model")
    manifest = load_retrieval_manifest(raw)
    docs = sorted(manifest["documents"], key=lambda d: d["id"])
    queries = sorted(manifest["queries"], key=lambda q: q["id"])
    depth = len(docs) if hybrid else k
    lexical = _lexical(docs, queries, depth)
    embedded = None
    requests = 0
    dimensions = None
    if model is not None:
        embedded, requests, dimensions = _embedding(
            docs, queries, model, port if port is not None else 1234, depth
        )
    rows = []
    for q in queries:
        ranking = lexical[q["id"]][:k]
        row = {
            "query_id": q["id"],
            "group": q["group"],
            "lexical": {"ranking": ranking, "metrics": _metrics(ranking, q["relevance"], k)},
        }
        if embedded is not None:
            ranking = embedded[q["id"]][:k]
            row["embedding"] = {"ranking": ranking, "metrics": _metrics(ranking, q["relevance"], k)}
        if hybrid and embedded is not None:
            ranking = _rrf(lexical[q["id"]], embedded[q["id"]], k)
            row["hybrid"] = {"ranking": ranking, "metrics": _metrics(ranking, q["relevance"], k)}
        rows.append(row)
    baseline = _summarize(rows, "lexical")
    candidate = _summarize(rows, "embedding") if embedded is not None else None
    return partial(
        {
            "profile": "labelled_retrieval_v1",
            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
            "documents": len(docs),
            "queries": len(queries),
            "k": k,
            "lexical_profile": "fts5_unicode61_bm25_or_v1",
            "lexical": baseline,
            "embedding_model": model,
            "embedding_dimensions": dimensions,
            "embedding": candidate,
            "ndcg_delta": candidate["overall"]["ndcg"] - baseline["overall"]["ndcg"]
            if candidate
            else None,
            "model_promotion_authorized": False,
            "rows": rows,
            **(
                {
                    "hybrid_profile": "rrf_equal_weight_full_corpus_k60_v1",
                    "hybrid": _summarize(rows, "hybrid"),
                    "hybrid_candidate_depth": depth,
                }
                if hybrid
                else {}
            ),
        },
        meta={
            "total": len(rows),
            "truncated": False,
            "data_age_days": None,
            "request_count": requests,
        },
        limitations=[
            "Caller-labelled bounded corpus; unlisted documents treated as nonrelevant.",
            "Macro Recall/MRR/nDCG at K; not a search ranking or generalization claim.",
            "Lexical FTS5 OR tokens and deterministic ID tie-break, no translation or stemming.",
            "Optional explicitly selected loopback model receives document/query text, not labels.",
            "No model revision attestation, cloud fallback, persistent index or promotion.",
            *(
                ["Hybrid uses equal-weight RRF over full rankings; no label tuning."]
                if hybrid
                else []
            ),
        ],
    )


def evaluate_retrieval_file(
    path: Path,
    *,
    k: int = 5,
    model: str | None = None,
    port: int | None = None,
    hybrid: bool = False,
) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read retrieval manifest") from exc
    return evaluate_retrieval(raw, k=k, model=model, port=port, hybrid=hybrid)
