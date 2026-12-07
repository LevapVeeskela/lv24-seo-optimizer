"""Bounded offline hreflang graph over explicitly supplied HTML snapshots."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from lv24_seo.analysis.canonical_graph import MAX_BYTES, MAX_DECLARATIONS, _identity, _observe
from lv24_seo.analysis.clusters import MAX_PAGES, _unique_pairs
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.regression import MAX_BYTES as MAX_HTML_BYTES
from lv24_seo.analysis.regression import DocumentGuard
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError

MAX_ORIGINS = 10
_LOCALE = re.compile(r"(?:[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|[0-9]{3}))?|x-default)")


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


class _Alternates(DocumentGuard):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[tuple[str, str]] = []
        self.base_present = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        direct_head = self.stack == ["html", "head"]
        super().handle_starttag(tag, attrs)
        if self.invalid or not direct_head or tag not in {"link", "base"}:
            return
        values = dict(attrs)
        if tag == "base" and "href" in values:
            self.base_present = True
        if tag != "link" or "hreflang" not in values:
            return
        if not any(
            key == "rel" and "alternate" in (value or "").lower().split() for key, value in attrs
        ):
            return
        lang = (values.get("hreflang") or "").lower()
        href = values.get("href") or ""
        if (
            len(values) != len(attrs)
            or len(self.entries) >= MAX_DECLARATIONS
            or not _LOCALE.fullmatch(lang)
            or not href
            or len(href) > 4096
            or "\\" in href
            or "#" in href
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in href)
        ):
            self.invalid = True
            return
        self.entries.append((lang, href))


def _observe_alternates(url: str, html: str | None) -> dict[str, Any]:
    canonical = _observe(url, html)
    row: dict[str, Any] = {
        "url": url,
        "snapshot_sha256": canonical["snapshot_sha256"],
        "canonical_state": canonical["declaration_state"],
        "canonical_targets": canonical["targets"],
        "state": "unknown",
        "declaration_count": None,
        "alternates": None,
        "self_locales": None,
        "conflicting_locales": None,
        "x_default": "unknown",
    }
    if html is None:
        return row
    observer = _Alternates()
    try:
        observer.feed(html.removeprefix("\ufeff"))
        observer.close()
        if not observer.complete:
            return row
        entries: set[tuple[str, str]] = set()
        for lang, href in observer.entries:
            parts = urlsplit(href)
            if observer.base_present and not parts.scheme:
                return row
            if parts.scheme and (parts.scheme not in {"http", "https"} or not parts.netloc):
                return row
            if href.startswith("///"):
                return row
            target, _ = _identity(urljoin(url, href))
            entries.add((lang, target))
    except (SeoError, ValueError, AssertionError, RecursionError):
        return row
    by_locale: dict[str, set[str]] = defaultdict(set)
    for lang, target in entries:
        by_locale[lang].add(target)
    row.update(
        state="observed",
        declaration_count=len(observer.entries),
        alternates=[{"locale": lang, "target": target} for lang, target in sorted(entries)],
        self_locales=sorted(lang for lang, target in entries if target == url),
        conflicting_locales=sorted(lang for lang, urls in by_locale.items() if len(urls) > 1),
        x_default="present"
        if "x-default" in by_locale
        else "absent"
        if entries
        else "not_applicable",
    )
    return row


def inspect_hreflang(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("hreflang manifest exceeds 2000000 bytes")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(manifest, dict)
            or set(manifest) != {"version", "origins", "pages"}
            or type(manifest["version"]) is not int
            or manifest["version"] != 1
        ):
            raise ValueError("manifest shape")
        values = manifest["origins"]
        if not isinstance(values, list) or not 1 <= len(values) <= MAX_ORIGINS:
            raise ValueError("origin count")
        origins = {normalize_page_origin(value) for value in values}
        if len(origins) != len(values):
            raise ValueError("duplicate origin")
        pages = manifest["pages"]
        if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
            raise ValueError("page count")
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid hreflang manifest") from exc
    rows: dict[str, dict[str, Any]] = {}
    for page in pages:
        if not isinstance(page, dict) or set(page) != {"url", "html"}:
            raise _invalid("invalid snapshot record")
        url, origin = _identity(page["url"])
        if url in rows or origin not in origins:
            raise _invalid("duplicate or out-of-scope snapshot")
        html = page["html"]
        if html is not None and not isinstance(html, str):
            raise _invalid("snapshot HTML must be a string or null")
        if isinstance(html, str):
            try:
                if len(html.encode("utf-8")) > MAX_HTML_BYTES:
                    raise _invalid("HTML snapshot exceeds 500000 byte limit")
            except UnicodeError as exc:
                raise _invalid("invalid snapshot Unicode") from exc
        rows[url] = _observe_alternates(url, html)

    adjacency: dict[str, set[str]] = {url: set() for url in rows}
    states: Counter[str] = Counter()
    edges = []
    incomplete = any(
        row["state"] == "unknown" or row["canonical_state"] in {"unknown", "conflicting"}
        for row in rows.values()
    )
    for source, row in sorted(rows.items()):
        for entry in row["alternates"] or []:
            target, locale = entry["target"], entry["locale"]
            back_locale = "not_applicable"
            target_row = rows.get(target)
            if target_row is None:
                _, host = _identity(target)
                reciprocity = "unlisted_target" if host in origins else "outside_origins"
            elif target_row["state"] == "unknown":
                reciprocity = "unknown_target"
            elif target == source:
                reciprocity = "self"
            else:
                back = {
                    item["locale"] for item in target_row["alternates"] if item["target"] == source
                }
                reciprocity = "reciprocal" if back else "missing_return"
                expected = set(row["self_locales"]) - {"x-default"}
                if back:
                    back_locale = (
                        "unknown"
                        if not expected
                        else "matches_observed_self_locale"
                        if back & expected
                        else "mismatch"
                    )
            if target_row is not None and source != target:
                adjacency[source].add(target)
                adjacency[target].add(source)
            if reciprocity in {"unlisted_target", "outside_origins", "unknown_target"}:
                incomplete = True
            states[reciprocity] += 1
            edges.append(
                {
                    "source": source,
                    "locale": locale,
                    "target": target,
                    "reciprocity": reciprocity,
                    "return_locale": back_locale,
                    "target_canonical_state": target_row["canonical_state"]
                    if target_row
                    else "unknown",
                }
            )
    components = []
    unseen = set(rows)
    while unseen:
        root = min(unseen)
        stack = [root]
        members = {root}
        unseen.remove(root)
        while stack:
            for node in sorted(adjacency[stack.pop()] & unseen):
                unseen.remove(node)
                members.add(node)
                stack.append(node)
        if len(members) == 1 and not rows[root]["alternates"]:
            continue
        locales: dict[str, set[str]] = defaultdict(set)
        for member in members:
            for item in rows[member]["alternates"] or []:
                locales[item["locale"]].add(item["target"])
        components.append(
            {
                "members": sorted(members),
                "observed_locale_conflicts": sorted(
                    locale for locale, targets in locales.items() if len(targets) > 1
                ),
            }
        )
    return partial(
        {
            "profile": "html_hreflang_clusters_v1",
            "origins": sorted(origins),
            "site_wide_complete": False,
            "counts": {
                "pages": len(rows),
                "edges": len(edges),
                "components": len(components),
                "unknown_pages": sum(row["state"] == "unknown" for row in rows.values()),
                "conflicting_locale_pages": sum(
                    bool(row["conflicting_locales"]) for row in rows.values()
                ),
                "missing_self_pages": sum(
                    bool(row["alternates"]) and not row["self_locales"] for row in rows.values()
                ),
                "without_x_default": sum(row["x_default"] == "absent" for row in rows.values()),
                "reciprocity": dict(sorted(states.items())),
            },
            "pages": [rows[url] for url in sorted(rows)],
            "edges": edges,
            "components": components,
        },
        meta={
            "source": "local_hreflang_manifest",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "total": len(rows),
            "truncated": incomplete,
            "complete": not incomplete,
            "data_age_days": None,
        },
        limitations=[
            "Caller supplies snapshots; no HTTP status or search-engine validation.",
            "Direct head alternate links only; XML sitemaps and HTTP Link headers excluded.",
            "Supported locale syntax is a bounded subset, not ISO or provider validation.",
            "Components are observed connectivity, not proof of translation equivalence.",
            "X-default absence is advisory, not a required-language validation failure.",
            "Canonical observations describe markup, not selected canonicals.",
            "Outside or unavailable targets stay unknown; review URLs before sharing.",
        ],
        strict=strict,
    )


def inspect_hreflang_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected a regular hreflang manifest file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read hreflang manifest file") from exc
    return inspect_hreflang(raw, strict=strict)
