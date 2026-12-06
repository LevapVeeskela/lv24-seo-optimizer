"""Bounded export of crawler observations, not a reconstruction from page hashes."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from lv24_seo.analysis.clusters import _url
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.topics import MAX_HEADINGS, MAX_PAGES, _phrase
from lv24_seo.core.errors import SeoError
from lv24_seo.crawl.models import PageData

MAX_EXPORT_BYTES = 1_500_000
MAX_LINKS_PER_PAGE = 1000


def _encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def export_observations(
    site_url: str,
    pages: list[PageData],
    sitemap_urls: list[str],
    *,
    crawl_incomplete: bool,
) -> dict[str, Any]:
    """Export exact requested URLs; redirected or unavailable sources stay unknown."""
    origin = normalize_page_origin(site_url)
    rows: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    omitted = 0
    used = 0

    def add(url: str, page: PageData | None) -> None:
        nonlocal used, omitted
        try:
            key, host = _url(url)
        except SeoError:
            omitted += 1
            return
        if host != origin:
            omitted += 1
            return
        if key in seen:
            # A second fetch of an identity cannot silently replace its observation.
            if page is not None and key in rows:
                rows[key].update(headings=None, links=None, state="duplicate_observation")
            return
        seen.add(key)
        if len(rows) >= MAX_PAGES:
            omitted += 1
            return
        row: dict[str, Any] = {
            "url": key,
            "state": "unobserved",
            "headings": None,
            "links": None,
        }
        if page is not None:
            row.update(status=page.status, fetched_at=page.fetched_at)
            try:
                final, final_origin = _url(page.final_url)
            except SeoError:
                final, final_origin = "", ""
            explicit_html = any(
                name.lower() == "content-type"
                and value.split(";", 1)[0].strip().lower() == "text/html"
                for name, value in page.headers.items()
            )
            if (
                page.status == 200
                and page.error is None
                and final == key
                and final_origin == origin
                and not page.downgraded
                and explicit_html
            ):
                row["state"] = "parsed"
                headings = ([page.title] if page.title else []) + [
                    item.get("text") for item in page.headings if item.get("level") in (1, 2, 3)
                ]
                if len(headings) <= MAX_HEADINGS:
                    try:
                        # Validate against the downstream topic profile without changing text.
                        row["headings"] = [h for h in headings if _phrase(h)]
                    except SeoError:
                        pass
                if len(page.links) <= MAX_LINKS_PER_PAGE:
                    try:
                        row["links"] = sorted({_url(link)[0] for link in page.links})
                    except SeoError:
                        pass
                if row["headings"] is None or row["links"] is None:
                    row["state"] = "partial"
        size = len(_encoded(row)) + 1
        if used + size > MAX_EXPORT_BYTES:
            row.update(headings=None, links=None, state="export_budget")
            size = len(_encoded(row)) + 1
        if used + size > MAX_EXPORT_BYTES:
            omitted += 1
            return
        rows[key] = row
        used += size

    for page in pages:
        add(page.url, page)
    for url in sitemap_urls:
        add(url, None)
    ordered = [rows[key] for key in sorted(rows)]
    unknown = sum(row["headings"] is None or row["links"] is None for row in ordered)
    # The existing crawler parser is tolerant. These are recovered markup observations,
    # never verified browser completeness. Preserve the export's own scope and fingerprint.
    data = {
        "profile": "crawl_observations_v1",
        "origin": origin,
        "pages": ordered,
        "counts": {"exported": len(ordered), "unknown": unknown, "omitted": omitted},
        "crawl_incomplete": crawl_incomplete,
        "truncated": bool(crawl_incomplete or unknown or omitted or not ordered),
        "limitations": [
            "Only recovered markup from this crawl; no rendered DOM or site-wide completeness.",
            "Redirected, failed, non-HTML or capped observations are unknown, not empty.",
            "URLs may contain query parameters; review before sharing exported evidence.",
            "Keep coverage metadata when adapting pages into topic or cluster manifests.",
        ],
    }
    return {**data, "sha256": hashlib.sha256(_encoded(data)).hexdigest()}
