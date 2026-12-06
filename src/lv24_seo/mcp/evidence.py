"""Bounded evidence analysis for MCP: explicit inputs, no arbitrary file paths."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from lv24_seo.analysis.aeo import inspect_content, inspect_content_url
from lv24_seo.analysis.clusters import inspect_clusters
from lv24_seo.analysis.decay import compare_page_collections
from lv24_seo.analysis.geo import inspect_geo
from lv24_seo.analysis.regression import FailOn, compare_html
from lv24_seo.analysis.schema_regression import compare_schema
from lv24_seo.analysis.topics import inspect_topics
from lv24_seo.core.errors import INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError
from lv24_seo.store.collection_reads import read_collection_pair

AuditMode = Literal[
    "policy", "content", "html_regression", "schema_regression", "clusters", "topics", "decay"
]
_MAX_HTML = 500_000
_MAX_MANIFEST = 2_000_000


def _bytes(value: str, cap: int) -> bytes:
    if len(value) > cap:
        raise SeoError(code=INVALID_INPUT, message="evidence input exceeds byte limit")
    try:
        raw = value.encode("utf-8")
    except UnicodeError as exc:
        raise SeoError(code=INVALID_INPUT, message="evidence input must be UTF-8") from exc
    if len(raw) > cap:
        raise SeoError(code=INVALID_INPUT, message="evidence input exceeds byte limit")
    return raw


def run_evidence_analysis(
    mode: AuditMode,
    *,
    url: str | None = None,
    html: str | None = None,
    baseline_html: str | None = None,
    candidate_html: str | None = None,
    manifest: dict[str, Any] | None = None,
    previous: str | None = None,
    current: str | None = None,
    strict: bool = False,
    fail_on: FailOn = FailOn.MEDIUM,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reuse the CLI analysis functions; accept only the selected mode's inputs."""
    supplied = {
        key
        for key, value in {
            "url": url,
            "html": html,
            "baseline_html": baseline_html,
            "candidate_html": candidate_html,
            "manifest": manifest,
            "previous": previous,
            "current": current,
        }.items()
        if value is not None
    }
    allowed = {
        "policy": ({"url"},),
        "content": ({"url"}, {"html"}),
        "html_regression": ({"baseline_html", "candidate_html"},),
        "schema_regression": ({"baseline_html", "candidate_html"},),
        "clusters": ({"manifest"},),
        "topics": ({"manifest"},),
        "decay": ({"previous", "current"},),
    }
    if supplied not in allowed.get(mode, ()) or (
        mode != "html_regression" and fail_on != FailOn.MEDIUM
    ):
        raise SeoError(code=INVALID_INPUT, message="inputs do not match selected evidence mode")
    if url is not None and (not url or len(url) > 4096):
        raise SeoError(code=INVALID_INPUT, message="invalid evidence URL length")
    if mode == "policy":
        assert url is not None
        return inspect_geo(url, strict=strict)
    if mode == "content":
        if url is not None:
            return inspect_content_url(url, strict=strict)
        assert html is not None
        _bytes(html, _MAX_HTML)
        return inspect_content(html, strict=strict)
    if mode in {"html_regression", "schema_regression"}:
        assert baseline_html is not None and candidate_html is not None
        baseline = _bytes(baseline_html, _MAX_HTML)
        candidate = _bytes(candidate_html, _MAX_HTML)
        if mode == "html_regression":
            return compare_html(baseline, candidate, fail_on=fail_on)
        return compare_schema(baseline, candidate)
    if mode in {"clusters", "topics"}:
        assert manifest is not None
        try:
            canonical = json.dumps(
                manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise SeoError(code=INVALID_INPUT, message="invalid manifest object") from exc
        raw = _bytes(canonical, _MAX_MANIFEST)
        if mode == "clusters":
            return inspect_clusters(raw, strict=strict)
        return inspect_topics(raw, strict=strict)
    assert mode == "decay" and previous is not None and current is not None
    if db_path is None:
        raise SeoError(code=UPSTREAM_UNAVAILABLE, message="workspace evidence store unavailable")
    old, new = read_collection_pair(db_path, previous, current)
    return compare_page_collections(old, new, strict=strict)
