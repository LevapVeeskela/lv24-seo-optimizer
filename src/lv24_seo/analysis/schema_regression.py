"""Offline regression of literal JSON-LD declarations and existing LV24 rule findings.

This does not expand JSON-LD contexts, resolve entities or certify rich results.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lv24_seo.analysis.regression import (
    EXIT_REGRESSION,
    MAX_BYTES,
    DocumentGuard,
    read_html_snapshot,
)
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.models import PageData, RuleContext
from lv24_seo.crawl.rules.base import Rule
from lv24_seo.crawl.rules.rule_jsonld_event import RULE as EVENT
from lv24_seo.crawl.rules.rule_jsonld_required import RULE as ARTICLE
from lv24_seo.crawl.rules.rule_schema_required import RULE as COMMON

MAX_BLOCKS = 100
MAX_NODES = 1000
MAX_GRAPH_DEPTH = 64
_PROFILE = "literal_jsonld_v1"
_URL = "https://snapshot.invalid/"
_RULES: dict[str, Rule | None] = {
    "Article": ARTICLE,
    "NewsArticle": ARTICLE,
    "BlogPosting": ARTICLE,
    "Event": EVENT,
    "Organization": None,
    "Product": COMMON,
    "Offer": COMMON,
    "BreadcrumbList": COMMON,
    "FAQPage": COMMON,
    "Recipe": COMMON,
    "JobPosting": COMMON,
    "VideoObject": COMMON,
    "LocalBusiness": COMMON,
    "Course": COMMON,
    "SoftwareApplication": COMMON,
}


class _Collector(DocumentGuard):
    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[str] = []
        self.parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        inactive = any(name in self.stack for name in ("template", "noscript"))
        super().handle_starttag(tag, attrs)
        if self.invalid or inactive or tag != "script":
            return
        types = [
            (value or "").split(";", 1)[0].strip().lower()
            for name, value in attrs
            if name == "type"
        ]
        if "application/ld+json" not in types:
            return
        if len(types) != 1 or any(name == "src" for name, _ in attrs):
            self.invalid = True
            return
        if len(self.blocks) >= MAX_BLOCKS:
            self.invalid = True
            return
        self.parts = []

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self.parts is not None:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag == "script" and self.parts is not None:
            self.blocks.append("".join(self.parts))
            self.parts = None


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("nonfinite JSON constant")


def _nodes(blocks: list[str]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    pending: list[tuple[Any, int]] = [
        (
            json.loads(block, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant),
            0,
        )
        for block in blocks
    ]
    visited = 0
    while pending:
        item, depth = pending.pop()
        visited += 1
        if depth > MAX_GRAPH_DEPTH or visited > MAX_NODES:
            raise ValueError("JSON-LD graph limit")
        if isinstance(item, list):
            if len(item) + len(pending) > MAX_NODES:
                raise ValueError("JSON-LD graph limit")
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, dict):
            nodes.append(item)
            if "@graph" in item:
                graph = item["@graph"]
                if not isinstance(graph, list):
                    raise ValueError("unsupported graph shape")
                pending.append((graph, depth + 1))
        else:
            raise ValueError("unsupported JSON-LD node")
    return nodes


@dataclass(frozen=True, slots=True)
class _Observation:
    sha256: str
    byte_count: int
    counts: dict[str, tuple[int, int]] | None
    blocks: int | None

    def evidence(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "bytes": self.byte_count,
            "state": "unknown" if self.counts is None else "observed",
            "jsonld_blocks": self.blocks,
        }


def _observe(raw: bytes) -> _Observation:
    if len(raw) > MAX_BYTES:
        raise SeoError(code=INVALID_INPUT, message="HTML snapshot exceeds 500000 byte limit")
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise SeoError(code=INVALID_INPUT, message="expected UTF-8 HTML snapshots") from exc
    digest = hashlib.sha256(raw).hexdigest()
    guard = _Collector()
    try:
        guard.feed(html)
        guard.close()
        if not guard.complete or guard.parts is not None:
            raise ValueError("incomplete document")
        nodes = _nodes(guard.blocks)
        counts = dict.fromkeys(_RULES, (0, 0))
        for node in nodes:
            value = node.get("@type", [])
            types = [value] if isinstance(value, str) else value
            if not isinstance(types, list) or any(
                not isinstance(name, str) or not name.strip() for name in types
            ):
                raise ValueError("unsupported type declaration")
            for name in sorted(set(types) & _RULES.keys()):
                declared, incomplete = counts[name]
                rule = _RULES[name]
                # Apply the existing rule to one literal type at a time. This avoids
                # page-level finding caps and does not infer a resolved entity identity.
                if rule is not None:
                    item = {**node, "@type": name}
                    item.pop("@graph", None)
                    page = PageData(url=_URL, status=200, final_url=_URL, jsonld=[item])
                    incomplete += bool(rule.run(RuleContext(pages=[page], site_url=_URL)))
                counts[name] = (declared + 1, incomplete)
    except (ValueError, RecursionError, AssertionError, OverflowError):
        return _Observation(digest, len(raw), None, None)
    return _Observation(digest, len(raw), counts, len(guard.blocks))


def compare_schema(baseline: bytes, candidate: bytes) -> dict[str, Any]:
    """Fail on loss of observed type declarations or increased incomplete node counts."""
    old, new = _observe(baseline), _observe(candidate)
    limits = [
        "Caller must supply comparable HTML snapshots of the same intended page.",
        "Literal supported JSON-LD types only; no context expansion or entity resolution.",
        "Nested property nodes, Microdata, RDFa and inactive markup are outside this profile.",
        "Existing LV24 field checks are not a current provider eligibility guarantee.",
        "Aggregate counts do not identify which entity changed or prove ranking impact.",
    ]
    data: dict[str, Any] = {
        "profile": _PROFILE,
        "baseline": old.evidence(),
        "candidate": new.evidence(),
        "state": "unknown",
        "changes": None,
        "blocking_types": None,
    }
    meta = {
        "source": "local_html_snapshots",
        "request_count": 0,
        "total": len(_RULES),
        "truncated": True,
        "complete": False,
        "gate_exit_code": 5,
    }
    if old.counts is None or new.counts is None:
        limits.append("Incomplete document or unsupported JSON-LD; no gate pass.")
        return partial(data, meta=meta, limitations=limits, strict=True)

    changes = []
    blocking = []
    for name in sorted(_RULES):
        old_declared, old_incomplete = old.counts[name]
        new_declared, new_incomplete = new.counts[name]
        removed = new_declared < old_declared
        increased = new_incomplete > old_incomplete
        if removed or increased:
            blocking.append(name)
        changes.append(
            {
                "type": name,
                "baseline_declared": old_declared,
                "candidate_declared": new_declared,
                "baseline_incomplete": old_incomplete,
                "candidate_incomplete": new_incomplete,
                "declaration_loss": removed,
                "incomplete_increased": increased,
                "field_check_applicable": _RULES[name] is not None,
            }
        )
    data.update(state="failed" if blocking else "passed", changes=changes, blocking_types=blocking)
    meta.update(truncated=False, complete=True, gate_exit_code=EXIT_REGRESSION if blocking else 0)
    return partial(data, meta=meta, limitations=limits, strict=True)


def compare_schema_files(baseline: Path, candidate: Path) -> dict[str, Any]:
    return compare_schema(read_html_snapshot(baseline), read_html_snapshot(candidate))
