"""Offline comparison of a caller-captured raw response and rendered DOM.

No JavaScript execution, browser startup, HTTP requests or persistence here.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from lv24_seo.analysis.canonical_graph import _identity, _observe
from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.analysis.regression import MAX_BYTES, DocumentGuard, read_html_snapshot
from lv24_seo.core.envelope import partial
from lv24_seo.crawl.html import parse_html


def _text(value: str | None) -> dict[str, Any]:
    return {
        "present": bool(value),
        "length": len(value or ""),
        "sha256": hashlib.sha256(value.encode()).hexdigest() if value is not None else None,
    }


def _snapshot(url: str, raw: bytes, expected: str) -> tuple[dict[str, Any], set[str]]:
    if len(raw) > MAX_BYTES:
        raise _invalid("HTML snapshot exceeds 500000 byte limit")
    digest = hashlib.sha256(raw).hexdigest()
    if expected != digest:
        raise _invalid("HTML snapshot SHA-256 mismatch")
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise _invalid("expected UTF-8 HTML snapshots") from exc
    result: dict[str, Any] = {
        "sha256": digest,
        "bytes": len(raw),
        "state": "unknown",
        "signals": None,
    }
    guard = DocumentGuard()
    try:
        guard.feed(html)
        guard.close()
    except (ValueError, AssertionError, RecursionError):
        return result, set()
    if not guard.complete:
        return result, set()
    page = parse_html(url, html)
    canonical = _observe(url, html)
    if page.error or canonical["declaration_state"] == "unknown":
        return result, set()
    links = set(page.links)
    robots = sorted(page.robots_directives)
    result.update(
        state="observed",
        signals={
            "title": _text(page.title),
            "description": _text(page.meta_description),
            "h1": {"count": len(page.h1), "sha256": fingerprint(page.h1)},
            "canonical": {
                "state": canonical["declaration_state"],
                "count": canonical["declaration_count"],
                "targets_sha256": fingerprint(canonical["targets"]),
            },
            "meta_robots": {
                "noindex_or_none": "noindex" in robots or "none" in robots,
                "directives_sha256": fingerprint(robots),
            },
            "links": {"unique_count": len(links), "sha256": fingerprint(sorted(links))},
            "jsonld_objects": len(page.jsonld),
            "word_count": page.word_count,
        },
    )
    return result, links


def compare_rendered(
    raw: bytes,
    rendered: bytes,
    *,
    url: str,
    raw_sha256: str,
    rendered_sha256: str,
    strict: bool = False,
) -> dict[str, Any]:
    """Only compare selected recovered markup signals, not rendering or indexability."""
    page_url, _ = _identity(url)
    old, old_links = _snapshot(page_url, raw, raw_sha256)
    new, new_links = _snapshot(page_url, rendered, rendered_sha256)
    complete = old["signals"] is not None and new["signals"] is not None
    changed = None
    delta = None
    if complete:
        changed = sorted(k for k in old["signals"] if old["signals"][k] != new["signals"][k])
        delta = {"added": len(new_links - old_links), "removed": len(old_links - new_links)}
    return partial(
        {
            "profile": "raw_rendered_markup_parity_v1",
            "url": page_url,
            "raw": old,
            "rendered": new,
            "state": "unknown" if not complete else "changed" if changed else "unchanged",
            "changed_signals": changed,
            "link_delta": delta,
            "rendering_verified": False,
            "execution_authorized": False,
        },
        meta={"request_count": 0, "truncated": not complete, "complete": False},
        limitations=[
            "Caller supplies same-URL snapshots; capture identity and timing are unverified.",
            "Only explicit complete HTML is compared; no browser error recovery.",
            "Signals are recovered from markup, not computed style, visible DOM or HTTP headers.",
            "JSON-LD count is not validity; robots and canonical do not prove indexability.",
            "No browser, JavaScript execution, network, storage writes or automated decisions.",
        ],
        strict=strict,
    )


def compare_rendered_files(
    raw: Path,
    rendered: Path,
    *,
    url: str,
    raw_sha256: str,
    rendered_sha256: str,
    strict: bool = False,
) -> dict[str, Any]:
    if raw.is_symlink() or rendered.is_symlink():
        raise _invalid("expected regular non-symlink snapshot files")
    return compare_rendered(
        read_html_snapshot(raw),
        read_html_snapshot(rendered),
        url=url,
        raw_sha256=raw_sha256,
        rendered_sha256=rendered_sha256,
        strict=strict,
    )
