"""Offline, evidence-scoped topology over a native crawl observations export."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, deque
from pathlib import Path
from typing import Any

from lv24_seo.analysis.clusters import _unique_pairs, _url
from lv24_seo.analysis.crawl_export import MAX_LINKS_PER_PAGE, _encoded
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.topics import MAX_HEADINGS, MAX_PAGES, MAX_PHRASE
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError

MAX_BYTES = 2_000_000
_PROFILE = "observed_link_topology_v1"
_UNKNOWN_STATES = {"unobserved", "duplicate_observation", "export_budget"}


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _canonical_url(value: object, origin: str | None = None) -> tuple[str, str]:
    key, host = _url(value)
    if key != value or (origin is not None and host != origin):
        raise _invalid("noncanonical or off-origin observation URL")
    return key, host


def _load(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("observations exceed 2000000 bytes")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(data, dict) or set(data) != {
            "profile",
            "origin",
            "pages",
            "counts",
            "crawl_incomplete",
            "truncated",
            "limitations",
            "sha256",
        }:
            raise ValueError("shape")
        if data["profile"] != "crawl_observations_v1":
            raise ValueError("profile")
        origin = normalize_page_origin(data["origin"])
        if origin != data["origin"]:
            raise ValueError("origin")
        body = {key: value for key, value in data.items() if key != "sha256"}
        if hashlib.sha256(_encoded(body)).hexdigest() != data["sha256"]:
            raise ValueError("fingerprint")
        if type(data["crawl_incomplete"]) is not bool or type(data["truncated"]) is not bool:
            raise ValueError("coverage")
        if not isinstance(data["limitations"], list) or not all(
            isinstance(item, str) for item in data["limitations"]
        ):
            raise ValueError("limitations")
        rows, counts = data["pages"], data["counts"]
        if not isinstance(rows, list) or len(rows) > MAX_PAGES:
            raise ValueError("page limit")
        if not isinstance(counts, dict) or set(counts) != {"exported", "unknown", "omitted"}:
            raise ValueError("counts")
        if any(type(n) is not int or not 0 <= n <= 2**53 - 1 for n in counts.values()):
            raise ValueError("counts")
        if counts["exported"] != len(rows):
            raise ValueError("export count")
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise _invalid("invalid native crawl observations or fingerprint") from exc
    return data


def inspect_orphans(raw: bytes, root: str, *, strict: bool = False) -> dict[str, Any]:
    """Compute positive graph evidence and conservative export-scoped negatives."""
    data = _load(raw)
    origin = data["origin"]
    root_url, root_origin = _url(root)
    if root_origin != origin:
        raise _invalid("root must belong to observation origin")
    observed: dict[str, set[str] | None] = {}
    unknown = 0
    external = 0
    for row in data["pages"]:
        if not isinstance(row, dict) or not {"url", "state", "headings", "links"} <= row.keys():
            raise _invalid("invalid observation row")
        if row.keys() - {"url", "state", "headings", "links", "status", "fetched_at"}:
            raise _invalid("unexpected observation fields")
        key, _ = _canonical_url(row["url"], origin)
        if key in observed:
            raise _invalid("duplicate observation URL")
        state, headings, links = row["state"], row["headings"], row["links"]
        if not isinstance(state, str):
            raise _invalid("invalid observation state")
        if headings is not None and (
            not isinstance(headings, list)
            or len(headings) > MAX_HEADINGS
            or not all(isinstance(h, str) and 1 <= len(h) <= MAX_PHRASE for h in headings)
        ):
            raise _invalid("invalid heading inventory")
        if state in _UNKNOWN_STATES:
            if headings is not None or links is not None:
                raise _invalid("unknown row carries observations")
        elif state in {"parsed", "partial"}:
            if type(row.get("status")) is not int or row["status"] != 200:
                raise _invalid("observed row must have status 200")
            if (state == "parsed") != (headings is not None and links is not None):
                raise _invalid("observation state inconsistent with coverage")
        else:
            raise _invalid("invalid observation state")
        unknown += headings is None or links is None
        if links is None:
            observed[key] = None
            continue
        if not isinstance(links, list) or len(links) > MAX_LINKS_PER_PAGE:
            raise _invalid("invalid link inventory")
        targets: set[str] = set()
        seen: set[str] = set()
        for link in links:
            target, host = _canonical_url(link)
            if target in seen:
                raise _invalid("duplicate observation link")
            seen.add(target)
            if host != origin:
                external += 1
            elif target != key:
                targets.add(target)
        observed[key] = targets

    counts = data["counts"]
    expected_truncated = bool(
        data["crawl_incomplete"] or unknown or counts["omitted"] or not observed
    )
    if unknown != counts["unknown"] or expected_truncated != data["truncated"]:
        raise _invalid("inconsistent observation coverage")
    inbound: Counter[str] = Counter()
    unlisted: set[str] = set()
    for observed_targets in observed.values():
        for target in observed_targets or ():
            if target in observed:
                inbound[target] += 1
            else:
                unlisted.add(target)

    root_observed = root_url in observed and observed[root_url] is not None
    depth: dict[str, int] = {}
    if root_observed:
        depth[root_url] = 0
        queue = deque([root_url])
        while queue:
            source = queue.popleft()
            for target in sorted(observed[source] or ()):
                if target in observed and target not in depth:
                    depth[target] = depth[source] + 1
                    queue.append(target)
    negative_complete = root_observed and not data["truncated"] and not unlisted
    rows = []
    classification: Counter[str] = Counter()
    for key in sorted(observed):
        links = observed[key]
        reachable = key in depth
        reachability = (
            "root"
            if key == root_url and root_observed
            else "observed_reachable"
            if reachable
            else "not_reached_within_export"
            if negative_complete
            else "unknown"
        )
        if key == root_url and root_observed:
            kind = "root"
        elif reachable:
            kind = "reachable"
        elif negative_complete:
            kind = "orphan_candidate" if not inbound[key] else "disconnected_candidate"
        else:
            kind = "unknown"
        classification[kind] += 1
        rows.append(
            {
                "url": key,
                "observed_inbound": inbound[key],
                "inbound_state": "observed_linked"
                if inbound[key]
                else "zero_within_export"
                if negative_complete
                else "unknown",
                "links_observed": links is not None,
                "depth": depth.get(key),
                "reachability": reachability,
                "classification": kind,
            }
        )

    return partial(
        {
            "profile": _PROFILE,
            "origin": origin,
            "root": root_url,
            "observation_sha256": data["sha256"],
            "site_wide_complete": False,
            "coverage": {
                "root_observed": root_observed,
                "negative_evidence_complete": negative_complete,
                "crawl_incomplete": data["crawl_incomplete"],
                "export_truncated": data["truncated"],
                "unknown_sources": sum(links is None for links in observed.values()),
                "omitted_observations": counts["omitted"],
                "unlisted_internal_targets": len(unlisted),
            },
            "counts": {
                "pages": len(rows),
                "observed_internal_edges": sum(inbound.values()),
                "external_link_entries": external,
                "root": classification["root"],
                "reachable": classification["reachable"],
                "orphan_candidates": classification["orphan_candidate"],
                "disconnected_candidates": classification["disconnected_candidate"],
                "unknown": classification["unknown"],
            },
            "pages": rows,
        },
        meta={
            "source": "local_crawl_observations",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "total": len(rows),
            "truncated": not negative_complete,
            "complete": negative_complete,
            "data_age_days": None,
        },
        limitations=[
            "Fingerprint verifies consistency, not authenticity or live site coverage.",
            "Only recovered same-origin markup links; self-links and fragments do not add inbound.",
            "Explicit root required; no inferred root or redirect alias.",
            "Reachable means an observed path of links, not a successful fetch of its target.",
            "Negative evidence is export-scoped and withheld for partial or open inventories.",
            "Candidates do not prove indexability, ranking impact or a site-wide orphan.",
            "URLs may contain query parameters; review before sharing.",
        ],
        strict=strict,
    )


def inspect_orphan_file(path: Path, root: str, *, strict: bool = False) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected a regular observations file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read observations file") from exc
    return inspect_orphans(raw, root, strict=strict)
