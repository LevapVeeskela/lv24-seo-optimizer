"""Bounded lexical topic candidates and competitor heading evidence.

No semantic embedding, search ranking, site-wide coverage or causal claims.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from lv24_seo.analysis.clusters import _invalid, _unique_pairs, _url
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.core.envelope import partial

MAX_BYTES = 2_000_000
MAX_PAGES = 500
MAX_HEADINGS = 30
MAX_PHRASE = 300
MAX_RESULTS = 100
_PROFILE = "observed_heading_topics_v1"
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


def inspect_topics(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("topic manifest exceeds byte limit")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(manifest, dict) or set(manifest) != {"version", "site", "competitors"}:
            raise ValueError("manifest shape")
        if type(manifest["version"]) is not int or manifest["version"] != 1:
            raise ValueError("manifest version")
        others = manifest["competitors"]
        if not isinstance(others, list) or len(others) > 5:
            raise ValueError("competitor count")
    except (ValueError, TypeError, RecursionError) as exc:
        raise _invalid("invalid version 1 topic manifest") from exc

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
    groups, unassigned = _candidates(own)
    capped = len(ordered) > MAX_RESULTS or len(groups) > MAX_RESULTS
    return partial(
        {
            "profile": _PROFILE,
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
            "truncated": bool(unknown or capped),
            "complete": not unknown and not capped,
            "total": len(ordered),
        },
        limitations=[
            "Caller-supplied heading inventories are not independently verified.",
            "Clusters are lexical candidates: complete-link Jaccard >= 0.6, 3 shared tokens.",
            "No stemming, translation, embeddings, ranking, or semantic equivalence claim.",
            "Gap means a phrase not observed in supplied own headings, not missing content.",
            "Null inventories are unknown. All coverage claims are manifest-scoped.",
            "Up to 100 groups/gaps, 5 evidence URLs per gap and 20 shared tokens per group.",
        ],
        strict=strict,
    )


def inspect_topic_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected a regular topic manifest file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read topic manifest file") from exc
    return inspect_topics(raw, strict=strict)
