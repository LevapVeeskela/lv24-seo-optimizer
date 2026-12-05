"""Bounded AEO observations, not a citation or content quality score.

Independent implementation inspired by agentic-seo's answer/citation scanners.
Only explicit HTML structure is observed; no browser or provider calls.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.geo import observe_robots, same_origin
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.fetcher import DEFAULT_USER_AGENT, Fetcher, is_allowed, parse_robots

MAX_BYTES = 500_000
MAX_DEPTH = 128
MAX_SAMPLES = 50
_HEADINGS = frozenset(f"h{i}" for i in range(1, 7))
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)
_EXCLUDE = frozenset(
    [
        "head",
        "script",
        "style",
        "noscript",
        "template",
        "nav",
        "header",
        "footer",
        "aside",
        "form",
        "svg",
        "math",
    ]
)


@dataclass(slots=True)
class _Frame:
    tag: str
    excluded: bool = False
    question: int | None = None
    preceding_question: int | None = None
    parts: list[str] = field(default_factory=list)


class _Observer(HTMLParser):
    """Observe explicitly closed sibling heading/paragraph pairs.

    The stack is deliberately not a browser's error-recovery DOM. On malformed
    structure or excessive depth stop making structural assertions.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack = [_Frame("#document")]
        self.capture: _Frame | None = None
        self.incomplete = False
        self.counts = dict.fromkeys(
            (
                "headings",
                "question_headings",
                "adjacent_paragraphs",
                "lists",
                "tables",
                "cite_elements",
                "blockquote_elements",
                "blockquote_cite_attributes",
                "footnote_reference_links",
                "author_links",
            ),
            0,
        )
        self.samples: list[dict[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.incomplete:
            return
        if len(self.stack) >= MAX_DEPTH:
            self.incomplete = True
            return
        parent = self.stack[-1]
        attr = dict(attrs)
        excluded = (
            parent.excluded
            or tag in _EXCLUDE
            or "hidden" in attr
            or (attr.get("aria-hidden") or "").lower().strip() == "true"
        )
        frame = _Frame(tag, excluded=excluded)
        if not parent.excluded:
            # A hidden/ignored intervening element also breaks literal adjacency.
            if not excluded and tag == "p":
                frame.preceding_question = parent.question
            parent.question = None
        if not excluded:
            if tag in _HEADINGS or tag == "p":
                if self.capture is not None:
                    self.incomplete = True
                    return
                self.capture = frame
            if tag == "a" and (attr.get("href") or "").strip():
                roles = (attr.get("role") or "").lower().split()
                rel = (attr.get("rel") or "").lower().split()
                if "doc-noteref" in roles and (attr.get("href") or "").startswith("#"):
                    self.counts["footnote_reference_links"] += 1
                if "author" in rel:
                    self.counts["author_links"] += 1
            if tag == "blockquote" and (attr.get("cite") or "").strip():
                self.counts["blockquote_cite_attributes"] += 1
        if tag == "br" and not excluded and self.capture is not None:
            self.capture.parts.append(" ")
        if tag not in _VOID:
            self.stack.append(frame)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self.incomplete or self.stack[-1].excluded:
            return
        if data.strip():
            self.stack[-1].question = None
        if self.capture is not None:
            self.capture.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.incomplete or tag in _VOID:
            return
        if len(self.stack) <= 1 or self.stack[-1].tag != tag:
            self.incomplete = True
            return
        frame = self.stack.pop()
        if frame.excluded:
            return
        if self.capture is frame:
            self.capture = None
            value = " ".join("".join(frame.parts).split())
            if tag in _HEADINGS and value:
                self.counts["headings"] += 1
                # Punctuation is language-neutral; do not guess interrogative intent.
                if value.endswith(("?", "\uff1f", "؟")):
                    self.counts["question_headings"] += 1
                    self.stack[-1].question = self.counts["headings"]
            elif tag == "p" and frame.preceding_question is not None and value:
                self.counts["adjacent_paragraphs"] += 1
                if len(self.samples) < MAX_SAMPLES:
                    self.samples.append(
                        {
                            "heading_ordinal": frame.preceding_question,
                            "answer_characters": len(value),
                        }
                    )
        if tag in {"ul", "ol"}:
            self.counts["lists"] += 1
        elif tag == "table":
            self.counts["tables"] += 1
        elif tag == "cite":
            self.counts["cite_elements"] += 1
        elif tag == "blockquote":
            self.counts["blockquote_elements"] += 1


def inspect_content(html: str, *, strict: bool = False) -> dict[str, Any]:
    """Return bounded counts from a supplied UTF-8 HTML document."""
    try:
        raw = html.encode("utf-8")
    except UnicodeError as exc:
        raise SeoError(code=INVALID_INPUT, message="expected UTF-8 HTML") from exc
    if len(raw) > MAX_BYTES:
        raise SeoError(code=INVALID_INPUT, message="HTML exceeds 500000 byte limit")
    observer = _Observer()
    try:
        observer.feed(html.removeprefix("\ufeff"))
        observer.close()
    except (ValueError, RecursionError, AssertionError):
        observer.incomplete = True
    incomplete = observer.incomplete or len(observer.stack) != 1
    # If markup is ambiguous, don't report partial positive or zero counts as complete.
    sampled = observer.counts["adjacent_paragraphs"] > len(observer.samples)
    limits = [
        "Static HTML only; explicitly closed elements, question punctuation, literal siblings.",
        "Excluded: head, navigation, headers, footers, forms, scripts and hidden markup.",
        "No CSS visibility, actual answer correctness, source verification or citation prediction.",
        "List/table/author/citation counts are markup signals, not quality or claim coverage.",
    ]
    if incomplete:
        limits.append("Malformed, unclosed or depth-limited markup; structural counts unavailable.")
    if sampled:
        limits.append("Adjacent paragraph samples capped at 50; counts include all observed pairs.")
    return partial(
        {
            "state": "unknown" if incomplete else "observed",
            "signals": None if incomplete else observer.counts,
            "answer_samples": [] if incomplete else observer.samples,
        },
        limitations=limits,
        strict=strict,
        meta={
            "total": None if incomplete else observer.counts["adjacent_paragraphs"],
            "truncated": incomplete or sampled,
            "complete": not incomplete and not sampled,
            "data_age_days": None,
            "source": "local_html",
            "request_count": 0,
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
        },
    )


def inspect_content_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    """Read only one bounded regular local file, never traverse links or URLs."""
    try:
        if not path.is_file():
            raise SeoError(code=INVALID_INPUT, message="expected a regular HTML file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise SeoError(code=INVALID_INPUT, message="HTML exceeds 500000 byte limit")
        content = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SeoError(code=INVALID_INPUT, message="cannot read UTF-8 HTML file") from exc
    result = inspect_content(content, strict=strict)
    result["meta"].update(source_sha256=hashlib.sha256(raw).hexdigest(), source_bytes=len(raw))
    return result


def inspect_content_url(
    url: str, *, fetcher: Fetcher | None = None, strict: bool = False
) -> dict[str, Any]:
    """Observe one HTML page using the existing robots and SSRF controls."""
    try:
        parts = urlsplit(url)
        origin = normalize_page_origin(f"{parts.scheme}://{parts.netloc}")
        if parts.fragment or any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError("ambiguous URL")
    except ValueError as exc:
        raise SeoError(code=INVALID_INPUT, message="expected an absolute HTTP(S) page URL") from exc
    if fetcher is None:
        with Fetcher(max_bytes=MAX_BYTES) as owned:
            return inspect_content_url(url, fetcher=owned, strict=strict)
    requests_before = fetcher.request_count
    robots, state, body = observe_robots(origin, fetcher)
    result: dict[str, Any] | None = None
    status: int | None = None
    fetched_at: str | None = None
    reason = "robots_unavailable"
    if state != "unknown":
        own = parse_robots(body, user_agent=DEFAULT_USER_AGENT)
        reason = "robots_disallowed"
        if is_allowed(own, url):
            reason = "crawl_delay_deferred"
            if (own.crawl_delay or 0) <= 5:
                fetcher.politeness_delay = max(fetcher.politeness_delay, own.crawl_delay or 0)
                response = fetcher.fetch(
                    url,
                    allow_url=lambda u: same_origin(u, origin) and is_allowed(own, u),
                    max_bytes=MAX_BYTES,
                )
                status = response.status or None
                fetched_at = response.fetched_at
                reason = "page_unavailable_or_unsupported"
                content_type = next(
                    (v for k, v in response.headers.items() if k.lower() == "content-type"), ""
                )
                mime, *parameters = content_type.lower().split(";")
                charsets = [
                    v.strip().strip('"')
                    for p in parameters
                    for k, sep, v in [p.partition("=")]
                    if sep and k.strip() == "charset"
                ]
                if (
                    not response.error
                    and status == 200
                    and mime.strip() == "text/html"
                    and all(c in {"utf-8", "utf8"} for c in charsets)
                ):
                    try:
                        decoded = response.body.decode("utf-8-sig")
                    except UnicodeError:
                        reason = "unsupported_encoding"
                    else:
                        result = inspect_content(decoded, strict=strict)
                        result["meta"].update(
                            source_sha256=hashlib.sha256(response.body).hexdigest(),
                            source_bytes=len(response.body),
                        )
    if result is None:
        result = partial(
            {"state": "unknown", "signals": None, "answer_samples": [], "reason": reason},
            limitations=["Page evidence unavailable; no structural conclusion is justified."],
            strict=strict,
            meta={
                "total": None,
                "truncated": True,
                "complete": False,
                "source_sha256": None,
                "source_bytes": None,
            },
        )
    result["meta"].update(
        source="http_html",
        origin=origin,
        http_status=status,
        fetched_at=fetched_at,
        robots_state=state,
        robots_http_status=robots.status or None,
        data_age_days=0 if status == 200 else None,
        request_count=fetcher.request_count - requests_before,
    )
    result["meta"]["limitations"].append(
        "Same-origin, robots-respecting fetch; no links or external sources verified."
    )
    return result
