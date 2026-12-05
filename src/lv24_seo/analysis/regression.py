"""Deterministic, offline regression gate for two HTML snapshots of one page.

Only a fixed set of existing single-page rules is evaluated. This is neither a
crawl-coverage claim nor a ranking prediction. No network, DB or provider use.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import RuleContext
from lv24_seo.crawl.rules.base import Rule
from lv24_seo.crawl.rules.rule_h1_missing import RULE as H1
from lv24_seo.crawl.rules.rule_image_alt_missing import RULE as ALT
from lv24_seo.crawl.rules.rule_image_loading_conflict import RULE as LOADING
from lv24_seo.crawl.rules.rule_meta_description_missing import RULE as DESCRIPTION
from lv24_seo.crawl.rules.rule_title_missing import RULE as TITLE

MAX_BYTES = 500_000
MAX_DEPTH = 128
EXIT_REGRESSION = 6
_PROFILE = "single_page_markup_v1"
_PLACEHOLDER_URL = "https://snapshot.invalid/"
_RULES: tuple[tuple[Rule, str | None], ...] = (
    (TITLE, None),
    (DESCRIPTION, None),
    (H1, None),
    (ALT, "missing"),
    (LOADING, "conflicting"),
)
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_VOID = frozenset(
    {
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
    }
)


class FailOn(StrEnum):
    """Minimum severity of a new or increased finding that blocks the gate."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class DocumentGuard(HTMLParser):
    """Conservative explicit-tag preflight, not a standards-validating browser DOM."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.root_seen = False
        self.children: list[str] = []
        self.invalid = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.invalid:
            return
        if len(self.stack) >= MAX_DEPTH:
            self.invalid = True
            return
        if not self.stack:
            if tag != "html" or self.root_seen:
                self.invalid = True
                return
            self.root_seen = True
        elif self.stack == ["html"]:
            if tag not in {"head", "body"} or tag in self.children:
                self.invalid = True
                return
            self.children.append(tag)
        elif tag in {"html", "head", "body"}:
            self.invalid = True
            return
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Non-void self-closing syntax requires browser/namespace interpretation.
        if tag not in _VOID:
            self.invalid = True
        else:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self.invalid:
            return
        if not self.stack or self.stack[-1] != tag:
            self.invalid = True
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if data.strip() and (not self.stack or self.stack == ["html"]):
            self.invalid = True

    @property
    def complete(self) -> bool:
        return (
            not self.invalid
            and not self.stack
            and self.root_seen
            and self.children == ["head", "body"]
        )


@dataclass(frozen=True, slots=True)
class _Snapshot:
    sha256: str
    byte_count: int
    counts: dict[str, int] | None

    def evidence(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "bytes": self.byte_count,
            "state": "unknown" if self.counts is None else "observed",
        }


def _snapshot(raw: bytes) -> _Snapshot:
    if len(raw) > MAX_BYTES:
        raise SeoError(code=INVALID_INPUT, message="HTML snapshot exceeds 500000 byte limit")
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise SeoError(code=INVALID_INPUT, message="expected UTF-8 HTML snapshots") from exc
    digest = hashlib.sha256(raw).hexdigest()
    guard = DocumentGuard()
    try:
        guard.feed(html)
        guard.close()
    except (ValueError, AssertionError, RecursionError):
        return _Snapshot(digest, len(raw), None)
    if not guard.complete:
        return _Snapshot(digest, len(raw), None)
    # The synthetic URL/status only satisfy the existing pure single-page rule
    # interface. No claim is made about a real URL, response code or indexing.
    page = parse_html(_PLACEHOLDER_URL, html)
    if page.error:
        return _Snapshot(digest, len(raw), None)
    ctx = RuleContext(pages=[page], site_url=_PLACEHOLDER_URL)
    counts: dict[str, int] = {}
    for rule, key in _RULES:
        issues = rule.run(ctx)
        counts[rule.id] = (
            len(issues) if key is None else sum(int(issue.detail[key]) for issue in issues)
        )
    return _Snapshot(digest, len(raw), counts)


def read_html_snapshot(path: Path) -> bytes:
    try:
        if not path.is_file():
            raise SeoError(code=INVALID_INPUT, message="expected a regular HTML snapshot file")
        with path.open("rb") as stream:
            return stream.read(MAX_BYTES + 1)
    except OSError as exc:
        raise SeoError(code=INVALID_INPUT, message="cannot read HTML snapshot file") from exc


def compare_html(
    baseline: bytes, candidate: bytes, *, fail_on: FailOn = FailOn.MEDIUM
) -> dict[str, Any]:
    """Compare exact counts with no inference about unobserved rules or pages."""
    old, new = _snapshot(baseline), _snapshot(candidate)
    threshold = _SEVERITY_RANK[fail_on.value]
    limitations = [
        "Caller must supply snapshots of the same page; identity is not verified.",
        "Fixed static single-page profile only; no live HTTP, rendering or indexability claim.",
        "Explicit html/head/body and matching tags required; no browser error recovery.",
        "Rule counts are markup findings, not ranking effects or site-wide coverage.",
    ]
    data: dict[str, Any] = {
        "profile": _PROFILE,
        "baseline": old.evidence(),
        "candidate": new.evidence(),
        "fail_on": fail_on.value,
        "state": "unknown",
        "changes": None,
        "blocking_rules": None,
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
        limitations.append("At least one snapshot is structurally incomplete; no gate pass.")
        return partial(data, meta=meta, limitations=limitations, strict=True)

    changes = []
    blocking = []
    for rule, _ in _RULES:
        previous, current = old.counts[rule.id], new.counts[rule.id]
        increased = current > previous
        changes.append(
            {
                "rule_id": rule.id,
                "severity": rule.severity,
                "baseline_count": previous,
                "candidate_count": current,
                "change": (
                    ("new" if previous == 0 else "increased")
                    if increased
                    else ("reduced" if current < previous else "unchanged")
                ),
            }
        )
        if increased and _SEVERITY_RANK[rule.severity] <= threshold:
            blocking.append(rule.id)
    data.update(state="failed" if blocking else "passed", changes=changes, blocking_rules=blocking)
    meta.update(truncated=False, complete=True, gate_exit_code=EXIT_REGRESSION if blocking else 0)
    return partial(data, meta=meta, limitations=limitations, strict=True)


def compare_html_files(
    baseline: Path, candidate: Path, *, fail_on: FailOn = FailOn.MEDIUM
) -> dict[str, Any]:
    return compare_html(
        read_html_snapshot(baseline), read_html_snapshot(candidate), fail_on=fail_on
    )
