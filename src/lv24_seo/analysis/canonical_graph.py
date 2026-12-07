"""Bounded canonical declaration graph over caller-supplied HTML snapshots."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from lv24_seo.analysis.clusters import MAX_PAGES, _unique_pairs, _url
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.regression import MAX_BYTES as MAX_HTML_BYTES
from lv24_seo.analysis.regression import DocumentGuard
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError

MAX_BYTES = 2_000_000
MAX_DECLARATIONS = 50
_PROFILE = "html_canonical_declarations_v1"


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _identity(value: object) -> tuple[str, str]:
    url, origin = _url(value)
    if not isinstance(value, str) or "#" in value:
        raise _invalid("canonical graph URLs must not contain fragments")
    return url, origin


class _Collector(DocumentGuard):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []
        self.base_present = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        direct_head = self.stack == ["html", "head"]
        super().handle_starttag(tag, attrs)
        if self.invalid or not direct_head or tag not in {"link", "base"}:
            return
        values = dict(attrs)
        if tag == "base" and "href" in values:
            self.base_present = True
        if tag != "link":
            return
        if not any(
            key == "rel" and "canonical" in (value or "").lower().split() for key, value in attrs
        ):
            return
        if len(values) != len(attrs) or len(self.hrefs) >= MAX_DECLARATIONS:
            self.invalid = True
            return
        href = values.get("href") or ""
        if (
            not href
            or len(href) > 4096
            or "\\" in href
            or "#" in href
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in href)
        ):
            self.invalid = True
            return
        self.hrefs.append(href)


def _observe(url: str, html: str | None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "url": url,
        "snapshot_sha256": None,
        "declaration_state": "unknown",
        "declaration_count": None,
        "targets": None,
    }
    if html is None:
        return row
    try:
        raw = html.encode("utf-8")
    except UnicodeError as exc:
        raise _invalid("invalid snapshot Unicode") from exc
    if len(raw) > MAX_HTML_BYTES:
        raise _invalid("HTML snapshot exceeds 500000 byte limit")
    row["snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
    observer = _Collector()
    try:
        observer.feed(html.removeprefix("\ufeff"))
        observer.close()
        if not observer.complete:
            return row
        targets = set()
        for href in observer.hrefs:
            parts = urlsplit(href)
            if observer.base_present and not parts.scheme:
                return row
            if parts.scheme and (parts.scheme not in {"http", "https"} or not parts.netloc):
                return row
            if href.startswith("///"):
                return row
            target, _ = _identity(urljoin(url, href))
            targets.add(target)
    except (SeoError, ValueError, AssertionError, RecursionError):
        return row
    ordered = sorted(targets)
    state = (
        "no_declaration"
        if not ordered
        else "conflicting"
        if len(ordered) > 1
        else "self"
        if ordered[0] == url
        else "single"
    )
    row.update(declaration_state=state, declaration_count=len(observer.hrefs), targets=ordered)
    return row


def inspect_canonicals(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise _invalid("canonical manifest exceeds 2000000 bytes")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(manifest, dict)
            or set(manifest) != {"version", "origin", "pages"}
            or type(manifest["version"]) is not int
            or manifest["version"] != 1
        ):
            raise ValueError("manifest shape")
        origin = normalize_page_origin(manifest["origin"])
        pages = manifest["pages"]
        if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
            raise ValueError("page count")
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid canonical manifest") from exc
    rows: dict[str, dict[str, Any]] = {}
    for page in pages:
        if not isinstance(page, dict) or set(page) != {"url", "html"}:
            raise _invalid("invalid snapshot record")
        url, host = _identity(page["url"])
        if url in rows or host != origin:
            raise _invalid("duplicate or off-origin snapshot")
        html = page["html"]
        if html is not None and not isinstance(html, str):
            raise _invalid("snapshot HTML must be a string or null")
        rows[url] = _observe(url, html)

    cycles: set[tuple[str, ...]] = set()
    states: Counter[str] = Counter()
    unresolved = {"unknown", "conflicting", "external_target", "unlisted_target"}
    for url, row in sorted(rows.items()):
        current = url
        seen: dict[str, int] = {}
        while True:
            if current in seen:
                members = tuple(sorted(list(seen)[seen[current] :]))
                cycles.add(members)
                state = "cycle" if url in members else "leads_to_cycle"
                terminal = None
                break
            if current not in rows:
                _, host = _identity(current)
                state = "unlisted_target" if host == origin else "external_target"
                terminal = current
                break
            node = rows[current]
            state = node["declaration_state"]
            if state != "single":
                terminal = current
                break
            seen[current] = len(seen)
            current = node["targets"][0]
        row.update(terminal_state=state, terminal_url=terminal, hops=len(seen))
        states[state] += 1

    incomplete = any(states[state] for state in unresolved)
    return partial(
        {
            "profile": _PROFILE,
            "origin": origin,
            "site_wide_complete": False,
            "counts": {
                "pages": len(rows),
                "duplicate_declaration_pages": sum(
                    (row["declaration_count"] or 0) > 1
                    and row["declaration_state"] != "conflicting"
                    for row in rows.values()
                ),
                "conflicting_declaration_pages": sum(
                    row["declaration_state"] == "conflicting" for row in rows.values()
                ),
                "cycles": len(cycles),
                "terminal_states": dict(sorted(states.items())),
            },
            "cycles": [list(group) for group in sorted(cycles)],
            "pages": [rows[url] for url in sorted(rows)],
        },
        meta={
            "source": "local_canonical_manifest",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "total": len(rows),
            "truncated": incomplete,
            "complete": not incomplete,
        },
        limitations=[
            "Caller supplies snapshot identities; no HTTP status or search-engine selection.",
            "Only direct HTML head link declarations; HTTP Link headers and rendered DOM excluded.",
            "Relative targets resolve against supplied URLs; base-dependent targets are unknown.",
            "Conflicts and absent/outside targets stop traversal; no speculative canonical choice.",
            "Self declarations are not cycles; intentional consolidation is not a defect.",
            "Completeness is limited to this supplied manifest, never the live site.",
            "URLs may contain query parameters; review before sharing.",
        ],
        strict=strict,
    )


def inspect_canonical_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    try:
        if not path.is_file():
            raise _invalid("expected a regular canonical manifest file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read canonical manifest file") from exc
    return inspect_canonicals(raw, strict=strict)
