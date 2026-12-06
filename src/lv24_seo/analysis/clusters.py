"""Audit explicitly assigned topical clusters and observed link inventories.

This is an offline editorial topology check, not automatic topic inference or a crawl.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.graph import normalize_url

MAX_BYTES = 2_000_000
MAX_PAGES = 500
MAX_LINKS = 50_000
_PROFILE = "editorial_cluster_links_v1"


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _url(value: object) -> tuple[str, str]:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise _invalid("expected bounded absolute HTTP(S) URL")
    try:
        if any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
            raise ValueError("ambiguous URL")
        parts = urlsplit(value)
        origin = normalize_page_origin(f"{parts.scheme}://{parts.netloc}")
        return normalize_url(value), origin
    except ValueError as exc:
        raise _invalid("invalid absolute HTTP(S) URL") from exc


def _label(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 120
        or value != value.strip()
        or any(ord(c) < 32 for c in value)
    ):
        raise _invalid("invalid cluster label")
    return value


def inspect_clusters(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    """Inspect one bounded manifest with explicit hubs and link observations."""
    if len(raw) > MAX_BYTES:
        raise _invalid("cluster manifest exceeds 2000000 bytes")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(manifest, dict) or set(manifest) != {
            "version",
            "origin",
            "hubs",
            "pages",
        }:
            raise ValueError("manifest shape")
        if type(manifest["version"]) is not int or manifest["version"] != 1:
            raise ValueError("manifest version")
        origin = normalize_page_origin(manifest["origin"])
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid version 1 cluster manifest") from exc
    hubs, rows = manifest["hubs"], manifest["pages"]
    if (
        not isinstance(hubs, dict)
        or not isinstance(rows, list)
        or not 1 <= len(rows) <= MAX_PAGES
        or not 1 <= len(hubs) <= len(rows)
    ):
        raise _invalid("invalid page or cluster count")
    assignments: dict[str, str] = {}
    observed: dict[str, set[str] | None] = {}
    total_links = 0
    external_links = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"url", "cluster", "links"}:
            raise _invalid("invalid page record")
        page, page_origin = _url(row["url"])
        label = _label(row["cluster"])
        if page_origin != origin or page in assignments or label not in hubs:
            raise _invalid("duplicate page, off-origin page or undeclared cluster")
        assignments[page] = label
        links = row["links"]
        if links is None:
            observed[page] = None
            continue
        if not isinstance(links, list):
            raise _invalid("links must be an observed list or null")
        total_links += len(links)
        if total_links > MAX_LINKS:
            raise _invalid("link inventory exceeds 50000 entries")
        targets: set[str] = set()
        for value in links:
            target, target_origin = _url(value)
            if target_origin != origin:
                external_links += 1
            elif target != page:
                targets.add(target)
        observed[page] = targets

    grouped: dict[str, list[str]] = {label: [] for label in hubs}
    for page, label in assignments.items():
        grouped[label].append(page)
    for label, value in hubs.items():
        _label(label)
        hub, hub_origin = _url(value)
        if hub_origin != origin or assignments.get(hub) != label:
            raise _invalid("hub must be a declared page of its cluster")
        hubs[label] = hub

    unknown_sources = sorted(page for page, links in observed.items() if links is None)
    inbound: dict[str, int] = dict.fromkeys(assignments, 0)
    internal_edges = 0
    cross_cluster_edges = 0
    outside_manifest_edges = 0
    for page, links in observed.items():
        for target in links or ():
            if target not in assignments:
                outside_manifest_edges += 1
                continue
            inbound[target] += 1
            if assignments[page] == assignments[target]:
                internal_edges += 1
            else:
                cross_cluster_edges += 1

    clusters = []
    for label, members in sorted(grouped.items()):
        hub = hubs[label]
        pairs = sorted(
            (source, target)
            for page in members
            if page != hub
            for source, target in ((hub, page), (page, hub))
        )
        gaps = []
        unknown = []
        linked = 0
        for source, target in pairs:
            links = observed[source]
            edge = {"source": source, "target": target}
            if links is None:
                unknown.append(edge)
            elif target not in links:
                gaps.append(edge)
            else:
                linked += 1
        clusters.append(
            {
                "cluster": label,
                "hub": hub,
                "pages": len(members),
                "expected_edges": len(pairs),
                "observed_edges": linked,
                "missing_in_observed_source": gaps,
                "unknown_edges": unknown,
            }
        )

    return partial(
        {
            "profile": _PROFILE,
            "origin": origin,
            "clusters": clusters,
            "counts": {
                "pages": len(assignments),
                "unknown_sources": len(unknown_sources),
                "within_cluster_edges": internal_edges,
                "cross_cluster_edges": cross_cluster_edges,
                "outside_manifest_edges": outside_manifest_edges,
                "external_link_entries": external_links,
            },
            "unknown_sources": unknown_sources,
            "zero_observed_inbound": sorted(page for page, count in inbound.items() if not count),
            "inbound_complete_within_manifest": not unknown_sources,
        },
        meta={
            "source": "local_cluster_manifest",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "total": len(clusters),
            "truncated": bool(unknown_sources),
            "complete": not unknown_sources,
        },
        limitations=[
            "Caller supplies assignments, hubs and link inventories; not independently verified.",
            "Only explicit hub/spoke edges are expected; no automatic topic inference or score.",
            "Null links are unknown, not empty. Zero observed inbound is not a site-wide orphan.",
            "Completeness is limited to this manifest, not the live site or its crawl coverage.",
        ],
        strict=strict,
    )


def inspect_cluster_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected a regular cluster manifest file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read cluster manifest file") from exc
    return inspect_clusters(raw, strict=strict)
