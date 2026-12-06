"""Bounded lexical or embedding topic candidates and competitor heading evidence.

No search ranking, site-wide coverage or causal claims.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

from lv24_seo.analysis.clusters import _invalid, _unique_pairs, _url
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import UPSTREAM_UNAVAILABLE, SeoError

MAX_BYTES = 2_000_000
MAX_PAGES = 500
MAX_HEADINGS = 30
MAX_PHRASE = 300
MAX_RESULTS = 100
_PROFILE = "observed_heading_topics_v1"
_EMBEDDING_PROFILE = "supplied_embedding_topics_v2"
_MAX_DIMENSIONS = 1024
_MIN_COSINE = 0.8
_LOCAL_MAX_PAGES = 64
_LOCAL_BATCH = 8
_LOCAL_RESPONSE_BYTES = 512_000
_LOCAL_DEADLINE_SECONDS = 120
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def _phrase(text: object) -> str:
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_PHRASE:
        raise _invalid("invalid heading length or type")
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        raise _invalid("invalid heading control character")
    value = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(_WORDS.findall(value))


def _tokens(phrases: set[str]) -> set[str]:
    tokens: set[str] = set()
    for phrase in phrases:
        for word in phrase.split():
            # Han and other unsegmented strings use overlapping character pairs.
            if any(unicodedata.name(c, "").startswith("CJK UNIFIED") for c in word):
                tokens.update(word[i : i + 2] for i in range(len(word) - 1))
            elif len(word) >= 2:
                tokens.add(word)
    return tokens


def _inventory(value: Any) -> tuple[str, dict[str, set[str] | None]]:
    if not isinstance(value, dict) or set(value) != {"origin", "pages"}:
        raise _invalid("invalid site inventory")
    try:
        origin = normalize_page_origin(value["origin"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise _invalid("invalid site origin") from exc
    rows = value["pages"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PAGES:
        raise _invalid("invalid inventory page count")
    result: dict[str, set[str] | None] = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"url", "headings"}:
            raise _invalid("invalid heading record")
        url, actual = _url(row["url"])
        if url in result or actual != origin:
            raise _invalid("duplicate or off-origin page")
        headings = row["headings"]
        if headings is None:
            result[url] = None
        else:
            if not isinstance(headings, list) or len(headings) > MAX_HEADINGS:
                raise _invalid("invalid heading inventory")
            result[url] = {phrase for h in headings if (phrase := _phrase(h))}
    return origin, result


def _candidates(pages: dict[str, set[str] | None]) -> tuple[list[dict[str, Any]], list[str]]:
    """Deterministic greedy complete-link grouping; no transitive similarity claim."""
    features = {url: _tokens(headings or set()) for url, headings in pages.items()}
    groups: list[list[str]] = []
    unassigned: list[str] = []
    for url, words in sorted(features.items()):
        if len(words) < 3:
            unassigned.append(url)
            continue
        for group in groups:
            if all(
                len(words & features[other]) >= 3
                and 5 * len(words & features[other]) >= 3 * len(words | features[other])
                for other in group
            ):
                group.append(url)
                break
        else:
            groups.append([url])
    output = []
    for group in groups:
        if len(group) < 2:
            unassigned.extend(group)
            continue
        common = set.intersection(*(features[url] for url in group))
        output.append({"pages": group, "shared_tokens": sorted(common)[:20]})
    return output, sorted(unassigned)


def _embedding_candidates(
    manifest: dict[str, Any], pages: dict[str, set[str] | None]
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    model = manifest["embedding_model"]
    dimensions = manifest["embedding_dimensions"]
    values = manifest["embeddings"]
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 128
        or any(ord(c) < 32 for c in model)
        or type(dimensions) is not int
        or not 2 <= dimensions <= _MAX_DIMENSIONS
        or not isinstance(values, dict)
        or set(values) != set(pages)
    ):
        raise _invalid("invalid embedding metadata or page coverage")
    vectors: dict[str, tuple[float, ...]] = {}
    unknown: list[str] = []
    for url, value in sorted(values.items()):
        if value is None:
            unknown.append(url)
            continue
        if (
            not pages[url]
            or not isinstance(value, list)
            or len(value) != dimensions
            or any(type(v) not in (int, float) for v in value)
        ):
            raise _invalid("invalid embedding vector or missing heading evidence")
        try:
            vector = tuple(float(v) for v in value)
        except (OverflowError, ValueError) as exc:
            raise _invalid("invalid embedding component") from exc
        if not all(math.isfinite(v) for v in vector):
            raise _invalid("nonfinite embedding component")
        scale = max(abs(v) for v in vector)
        if scale == 0:
            raise _invalid("zero embedding vector")
        scaled = tuple(v / scale for v in vector)
        norm = math.hypot(*scaled)
        vectors[url] = tuple(v / norm for v in scaled)

    def cosine(left: str, right: str) -> float:
        return max(
            -1.0,
            min(1.0, math.fsum(a * b for a, b in zip(vectors[left], vectors[right], strict=True))),
        )

    groups: list[list[str]] = []
    minimums: list[float] = []
    for url in sorted(vectors):
        for index, group in enumerate(groups):
            similarity = min(cosine(url, member) for member in group)
            if similarity >= _MIN_COSINE:
                group.append(url)
                minimums[index] = min(minimums[index], similarity)
                break
        else:
            groups.append([url])
            minimums.append(1.0)
    output: list[dict[str, Any]] = []
    unassigned = list(unknown)
    for group, minimum in zip(groups, minimums, strict=True):
        if len(group) < 2:
            unassigned.extend(group)
        else:
            output.append({"pages": group, "min_pair_cosine": round(minimum, 6)})
    return output, sorted(unassigned), unknown


def inspect_topics(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("topic manifest exceeds byte limit")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(manifest, dict) or type(manifest.get("version")) is not int:
            raise ValueError("manifest version")
        version = manifest["version"]
        keys = {"version", "site", "competitors"}
        if version == 2:
            keys |= {"embedding_model", "embedding_dimensions", "embeddings"}
        if version not in (1, 2) or set(manifest) != keys:
            raise ValueError("manifest shape or version")
        others = manifest["competitors"]
        if not isinstance(others, list) or len(others) > 5:
            raise ValueError("competitor count")
    except (ValueError, TypeError, RecursionError) as exc:
        raise _invalid("invalid topic manifest") from exc

    origin, own = _inventory(manifest["site"])
    competitors = [_inventory(value) for value in others]
    origins = {origin, *(host for host, _ in competitors)}
    if len(origins) != len(competitors) + 1:
        raise _invalid("site and competitors must have distinct origins")
    total = len(own) + sum(len(pages) for _, pages in competitors)
    if total > MAX_PAGES:
        raise _invalid("total page inventory exceeds 500 pages")
    known = set().union(*(headings or set() for headings in own.values()))
    own_unknown = sorted(url for url, headings in own.items() if headings is None)
    unknown = len(own_unknown)
    gaps: dict[str, set[str]] = defaultdict(set)
    for _, pages in competitors:
        unknown += sum(headings is None for headings in pages.values())
        for url, headings in pages.items():
            for phrase in (headings or set()) - known:
                gaps[phrase].add(url)
    ordered = sorted(gaps.items(), key=lambda item: (-len(item[1]), item[0]))
    embedding_metadata: dict[str, Any] = {}
    embedding_unknown: list[str] = []
    if version == 2:
        groups, unassigned, embedding_unknown = _embedding_candidates(manifest, own)
        embedding_metadata = {
            "embedding_model": manifest["embedding_model"],
            "embedding_dimensions": manifest["embedding_dimensions"],
            "min_cosine": _MIN_COSINE,
            "unknown_embedding_sources": embedding_unknown,
        }
    else:
        groups, unassigned = _candidates(own)
    capped = len(ordered) > MAX_RESULTS or len(groups) > MAX_RESULTS
    incomplete = bool(unknown or capped or embedding_unknown)
    return partial(
        {
            "profile": _EMBEDDING_PROFILE if version == 2 else _PROFILE,
            **embedding_metadata,
            "origin": origin,
            "cluster_candidates": groups[:MAX_RESULTS],
            "unassigned": unassigned,
            "gap_candidates": [
                {
                    "heading_phrase": phrase,
                    "competitor_page_count": len(urls),
                    "example_pages": sorted(urls)[:5],
                    "own_state": "unknown" if own_unknown else "not_observed_in_supplied_pages",
                }
                for phrase, urls in ordered[:MAX_RESULTS]
            ],
            "counts": {
                "pages": total,
                "own_pages": len(own),
                "unknown_sources": unknown,
                "cluster_candidates": len(groups),
                "gap_candidates": len(ordered),
            },
            "unknown_own_sources": own_unknown,
        },
        meta={
            "source": "local_topic_manifest",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "truncated": incomplete,
            "complete": not incomplete,
            "total": len(ordered),
        },
        limitations=[
            "Caller-supplied heading inventories are not independently verified.",
            *(
                [
                    "Clusters use caller-supplied embeddings: complete-link cosine >= 0.8.",
                    "Model identity and embedding derivation are not independently verified.",
                    "Unknown vectors remain unassigned; gap candidates remain lexical.",
                ]
                if version == 2
                else [
                    "Clusters are lexical candidates: "
                    "complete-link Jaccard >= 0.6, 3 shared tokens.",
                    "No stemming, translation, embeddings, ranking, or semantic equivalence claim.",
                ]
            ),
            "Gap means a phrase not observed in supplied own headings, not missing content.",
            "Null inventories are unknown. All coverage claims are manifest-scoped.",
            "Up to 100 groups/gaps, 5 evidence URLs per gap and 20 shared tokens per group.",
        ],
        strict=strict,
    )


def _read_topic_file(path: Path) -> bytes:
    try:
        if not path.is_file():
            raise _invalid("expected a regular topic manifest file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read topic manifest file") from exc
    return raw


def inspect_topic_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    return inspect_topics(_read_topic_file(path), strict=strict)


def _encoder_error() -> SeoError:
    return SeoError(
        code=UPSTREAM_UNAVAILABLE,
        message="local embedding server returned unavailable or invalid evidence",
        next_action="check the loopback server, loaded embedding model and response format",
    )


def _local_client() -> httpx.Client:
    return httpx.Client(
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(15.0, connect=3.0),
        headers={"Accept-Encoding": "identity"},
    )


def _encode_batch(
    client: httpx.Client, port: int, model: str, inputs: list[str], deadline: float
) -> list[list[float]]:
    try:
        if time.monotonic() >= deadline:
            raise ValueError("deadline")
        with client.stream(
            "POST",
            f"http://127.0.0.1:{port}/v1/embeddings",
            json={"model": model, "input": inputs},
        ) as response:
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity").lower() != "identity"
            ):
                raise ValueError("response")
            body = bytearray()
            for chunk in response.iter_raw(chunk_size=16_384):
                if len(body) + len(chunk) > _LOCAL_RESPONSE_BYTES or time.monotonic() >= deadline:
                    raise ValueError("response limit")
                body.extend(chunk)
        data = json.loads(body, object_pairs_hook=_unique_pairs)
        if not isinstance(data, dict) or data.get("model") != model:
            raise ValueError("model identity")
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) != len(inputs):
            raise ValueError("batch coverage")
        ordered: dict[int, list[float]] = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("embedding row")
            index = row.get("index")
            vector = row.get("embedding")
            if (
                type(index) is not int
                or not 0 <= index < len(inputs)
                or index in ordered
                or not isinstance(vector, list)
                or not 2 <= len(vector) <= _MAX_DIMENSIONS
                or any(type(v) not in (float, int) for v in vector)
            ):
                raise ValueError("embedding record")
            numbers = [float(v) for v in vector]
            if not all(math.isfinite(v) for v in numbers) or not any(numbers):
                raise ValueError("invalid vector")
            ordered[index] = numbers
        return [ordered[i] for i in range(len(inputs))]
    except (httpx.HTTPError, ValueError, OverflowError, RecursionError) as exc:
        raise _encoder_error() from exc


def inspect_local_topics(
    path: Path, *, model: str, port: int = 1234, strict: bool = False
) -> dict[str, Any]:
    """Explicit CLI-only loopback inference; never fall back to remote or lexical mode."""
    if (
        not model.strip()
        or len(model) > 128
        or any(ord(c) < 32 for c in model)
        or not 1 <= port <= 65535
    ):
        raise _invalid("invalid local embedding model or port")
    raw = _read_topic_file(path)
    # Validate all inventory and coverage constraints before sending heading evidence.
    result = inspect_topics(raw, strict=strict)
    if result["data"]["profile"] != _PROFILE:
        raise _invalid("local encoding requires a version 1 topic manifest")
    manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
    _, pages = _inventory(manifest["site"])
    eligible = [(url, sorted(headings)) for url, headings in sorted(pages.items()) if headings]
    if not 1 <= len(eligible) <= _LOCAL_MAX_PAGES:
        raise _invalid("local encoding requires 1 to 64 pages with observed headings")
    vectors: dict[str, list[float] | None] = dict.fromkeys(pages)
    dimensions: int | None = None
    requests = 0
    deadline = time.monotonic() + _LOCAL_DEADLINE_SECONDS
    with _local_client() as client:
        for start in range(0, len(eligible), _LOCAL_BATCH):
            batch = eligible[start : start + _LOCAL_BATCH]
            encoded = _encode_batch(
                client, port, model, ["\n".join(headings) for _, headings in batch], deadline
            )
            requests += 1
            for (url, _), vector in zip(batch, encoded, strict=True):
                if dimensions is None:
                    dimensions = len(vector)
                if len(vector) != dimensions:
                    raise _encoder_error()
                vectors[url] = vector
    manifest.update(
        version=2,
        embedding_model=model,
        embedding_dimensions=dimensions,
        embeddings=vectors,
    )
    generated = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    result = inspect_topics(generated, strict=strict)
    result["meta"].update(
        source="local_loopback_encoder",
        input_sha256=hashlib.sha256(raw).hexdigest(),
        input_bytes=len(raw),
        request_count=requests,
    )
    result["meta"]["limitations"].extend(
        [
            "Only normalized own headings sent to the explicitly selected loopback server.",
            "Local model execution, revision, and semantic quality are not independently verified.",
            "The generated manifest must fit the same 2 MB input limit.",
        ]
    )
    return result
