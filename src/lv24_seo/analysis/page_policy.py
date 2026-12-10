"""Opt-in narrow crawl evidence and exact-URL declarative intent.

No raw response is retained. The legacy crawl profile is untouched unless a caller
explicitly enables these observations or supplies a policy file.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lv24_seo.analysis.canonical_graph import _identity, _observe
from lv24_seo.analysis.clusters import MAX_PAGES, _unique_pairs
from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.analysis.regression import MAX_BYTES as MAX_HTML_BYTES
from lv24_seo.analysis.regression import DocumentGuard
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.models import Issue, PageData

MAX_POLICY_BYTES = 2_000_000
MAX_EVIDENCE_BYTES = 1_500_000
PROFILE = "crawl_finding_observations_v1"
RULE_IDS = ("canonical-mismatch", "noindex-on-200")
OBSERVATIONS = frozenset({"pass", "fail", "not_evaluated", "suppressed"})
_ROBOTS_TOKENS = frozenset(
    {
        "index",
        "noindex",
        "follow",
        "nofollow",
        "none",
        "all",
        "noarchive",
        "nosnippet",
        "noimageindex",
        "nocache",
        "notranslate",
    }
)


def encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def fingerprint(value: Any) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


@dataclass(frozen=True, slots=True)
class PagePolicy:
    url: str
    expected_indexability: str
    canonical_behavior: str
    canonical_target: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "expected_indexability": self.expected_indexability,
            "canonical_behavior": self.canonical_behavior,
            "canonical_target": self.canonical_target,
        }


@dataclass(frozen=True, slots=True)
class PolicySet:
    origin: str
    pages: dict[str, PagePolicy]

    @property
    def sha256(self) -> str:
        return fingerprint(
            {
                "version": 1,
                "origin": self.origin,
                "pages": [self.pages[url].as_dict() for url in sorted(self.pages)],
            }
        )


def load_policy(raw: bytes) -> PolicySet:
    if len(raw) > MAX_POLICY_BYTES:
        raise _invalid("page policy exceeds 2000000 bytes")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "origin", "pages"}
            or type(data["version"]) is not int
            or data["version"] != 1
        ):
            raise ValueError("policy shape")
        origin = normalize_page_origin(data["origin"])
        rows = data["pages"]
        if not isinstance(rows, list) or len(rows) > MAX_PAGES:
            raise ValueError("policy count")
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise _invalid("invalid version 1 page policy") from exc
    policies: dict[str, PagePolicy] = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "url",
            "expected_indexability",
            "canonical_behavior",
            "canonical_target",
        }:
            raise _invalid("invalid page policy record")
        url, host = _identity(row["url"])
        if url in policies or host != origin:
            raise _invalid("duplicate or off-origin page policy")
        indexability = row["expected_indexability"]
        behavior = row["canonical_behavior"]
        target = row["canonical_target"]
        if not isinstance(indexability, str) or indexability not in {"any", "indexable", "noindex"}:
            raise _invalid("invalid expected_indexability")
        if not isinstance(behavior, str) or behavior not in {"any", "self", "target"}:
            raise _invalid("invalid canonical_behavior")
        if behavior == "target":
            target, _ = _identity(target)
            if target == url:
                raise _invalid("use self for a self canonical policy")
        elif target is not None:
            raise _invalid("canonical_target requires target behavior")
        if indexability == "any" and behavior == "any":
            raise _invalid("page policy must declare at least one expectation")
        policies[url] = PagePolicy(url, indexability, behavior, target)
    return PolicySet(origin, policies)


def read_policy(path: Path) -> PolicySet:
    try:
        if not path.is_file():
            raise _invalid("expected a regular page policy file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_POLICY_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read page policy file") from exc
    return load_policy(raw)


class _Robots(DocumentGuard):
    def __init__(self) -> None:
        super().__init__()
        self.values: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        direct_head = self.stack == ["html", "head"]
        super().handle_starttag(tag, attrs)
        if self.invalid or not direct_head or tag != "meta":
            return
        if not any(key == "name" and (value or "").lower() == "robots" for key, value in attrs):
            return
        values = dict(attrs)
        if len(values) != len(attrs) or not values.get("content") or len(self.values) >= 50:
            self.invalid = True
            return
        self.values.append(values["content"] or "")


def _robots_noindex(html: str, headers: Mapping[str, str]) -> bool | None:
    observer = _Robots()
    try:
        observer.feed(html.removeprefix("\ufeff"))
        observer.close()
    except (ValueError, AssertionError, RecursionError):
        return None
    if not observer.complete:
        return None
    values = [value for key, value in headers.items() if key.lower() == "x-robots-tag"]
    if len(values) > 1:
        return None
    tokens = set(re.split(r"[, \t\r\n\f]+", ",".join(observer.values + values).lower().strip()))
    tokens.discard("")
    if tokens - _ROBOTS_TOKENS:
        return None
    excluded = bool(tokens & {"noindex", "none"})
    if excluded and tokens & {"index", "all"}:
        return None
    return excluded


def _snapshot(page: PageData, result: object, url: str) -> dict[str, Any] | None:
    """Only explicit successful same-identity UTF-8 HTML responses are applicable."""
    try:
        final, _ = _identity(page.final_url)
    except SeoError:
        return None
    if (
        page.status != 200
        or page.error is not None
        or page.downgraded
        or final != url
        or len(page.redirect_chain) > 1
    ):
        return None
    mime = [value for key, value in page.headers.items() if key.lower() == "content-type"]
    if len(mime) != 1:
        return None
    parts = [part.strip().lower() for part in mime[0].split(";")]
    if parts[0] != "text/html":
        return None
    body = getattr(result, "body", None)
    if not isinstance(body, bytes) or len(body) > MAX_HTML_BYTES:
        return None
    # Without a declared charset, only ASCII is unambiguous in this profile.
    params = [part for part in parts[1:] if part]
    if params not in ([], ["charset=utf-8"], ['charset="utf-8"']):
        return None
    if not params and not body.isascii():
        return None
    try:
        html = body.decode("utf-8")
    except UnicodeError:
        return None
    canonical = _observe(url, html)
    return {
        "snapshot_sha256": hashlib.sha256(body).hexdigest(),
        "noindex": _robots_noindex(html, page.headers),
        "canonical_state": canonical["declaration_state"],
        "canonical_targets": canonical["targets"],
    }


def _policy_checks(policy: PagePolicy | None, fact: dict[str, Any] | None) -> dict[str, str]:
    if policy is None:
        return {"indexability": "not_applicable", "canonical": "not_applicable"}
    indexability = "not_applicable"
    canonical = "not_applicable"
    if policy.expected_indexability != "any":
        value = fact["noindex"] if fact else None
        indexability = (
            "unknown"
            if value is None
            else "observed"
            if value == (policy.expected_indexability == "noindex")
            else "violation"
        )
    if policy.canonical_behavior != "any":
        state = fact["canonical_state"] if fact else "unknown"
        expected = policy.url if policy.canonical_behavior == "self" else policy.canonical_target
        canonical = (
            "unknown"
            if state in {"unknown", "conflicting"}
            else "observed"
            if fact and fact["canonical_targets"] == [expected]
            else "violation"
        )
    return {"indexability": indexability, "canonical": canonical}


def _rule_observations(
    fact: dict[str, Any] | None,
    legacy_failures: set[str],
    policy: PagePolicy | None,
    checks: dict[str, str],
) -> dict[str, str]:
    states = dict.fromkeys(RULE_IDS, "not_evaluated")
    if fact is None:
        return states
    noindex = fact["noindex"]
    canonical_state = fact["canonical_state"]
    facts = {
        "noindex-on-200": noindex,
        "canonical-mismatch": (
            True if canonical_state == "single" else False if canonical_state == "self" else None
        ),
    }
    for rule_id, value in facts.items():
        # Never turn divergent legacy/parser semantics into evidence of a pass or suppression.
        if value is not None and value == (rule_id in legacy_failures):
            states[rule_id] = "fail" if value else "pass"
    if policy:
        if (
            states["noindex-on-200"] == "fail"
            and policy.expected_indexability == "noindex"
            and checks["indexability"] == "observed"
        ):
            states["noindex-on-200"] = "suppressed"
        if (
            states["canonical-mismatch"] == "fail"
            and policy.canonical_behavior == "target"
            and checks["canonical"] == "observed"
        ):
            states["canonical-mismatch"] = "suppressed"
    return states


class FindingCollector:
    """Collect at most 500 narrow evidence rows without retaining HTML bodies."""

    def __init__(
        self,
        start_url: str,
        policy: PolicySet | None = None,
        *,
        user_agent: str,
        respect_robots: bool,
    ) -> None:
        self.start_url, self.origin = _identity(start_url)
        if policy is not None and policy.origin != self.origin:
            raise _invalid("page policy origin does not match crawl start")
        self.policy = policy or PolicySet(self.origin, {})
        self.settings_sha256 = fingerprint(
            {
                "user_agent": user_agent,
                "respect_robots": respect_robots,
            }
        )
        self.facts: dict[str, dict[str, Any] | None] = {}

    def bind_acquisition(
        self, *, workers: int, max_query_variants: int | None, adaptive: bool = False
    ) -> None:
        """Distinguish opt-in acquisition modes before serializing evidence."""
        if workers > 1 or max_query_variants is not None:
            self.settings_sha256 = fingerprint(
                {
                    "base_settings_sha256": self.settings_sha256,
                    "workers": workers,
                    "cookie_profile": "stateless_batch_v1" if workers > 1 else "serial_v1",
                    "max_query_variants": max_query_variants,
                    **({"adaptive_profile": "batch_aimd_v1"} if adaptive else {}),
                }
            )

    def capture(self, page: PageData, result: object) -> None:
        try:
            url, host = _identity(page.url)
        except SeoError:
            return
        if host != self.origin:
            return
        if url in self.facts:
            self.facts[url] = None
        elif len(self.facts) < MAX_PAGES:
            self.facts[url] = _snapshot(page, result, url)

    def finish(
        self,
        pages: list[PageData],
        issues: list[Issue],
        *,
        crawl_incomplete: bool,
    ) -> tuple[dict[str, Any], list[Issue]]:
        observed_urls: set[str] = set()
        omitted = 0
        duplicates: set[str] = set()
        for page in pages:
            try:
                url, host = _identity(page.url)
            except SeoError:
                omitted += 1
                continue
            if host != self.origin:
                omitted += 1
                continue
            if url in observed_urls:
                duplicates.add(url)
            observed_urls.add(url)
        urls = observed_urls | self.policy.pages.keys()
        failures: dict[str, set[str]] = {}
        for issue in issues:
            if issue.rule_id not in RULE_IDS:
                continue
            try:
                url, host = _identity(issue.url)
            except SeoError:
                continue
            if host == self.origin:
                failures.setdefault(url, set()).add(issue.rule_id)
        rows: list[dict[str, Any]] = []
        suppressed: set[tuple[str, str]] = set()
        used = 0
        for url in sorted(urls):
            if len(rows) >= MAX_PAGES:
                omitted += 1
                continue
            fact = None if url in duplicates else self.facts.get(url)
            policy = self.policy.pages.get(url)
            checks = _policy_checks(policy, fact)
            states = _rule_observations(fact, failures.get(url, set()), policy, checks)
            row = {
                "url": url,
                "snapshot_sha256": fact["snapshot_sha256"] if fact else None,
                "noindex": fact["noindex"] if fact else None,
                "canonical_state": fact["canonical_state"] if fact else "unknown",
                "canonical_targets": fact["canonical_targets"] if fact else None,
                "policy": policy.as_dict() if policy else None,
                "policy_checks": checks,
                "observations": states,
            }
            size = len(encoded(row)) + 1
            if used + size > MAX_EVIDENCE_BYTES:
                omitted += 1
                continue
            used += size
            rows.append(row)
            suppressed.update(
                (url, rule) for rule, state in states.items() if state == "suppressed"
            )
        unknown = sum(
            state == "not_evaluated" for row in rows for state in row["observations"].values()
        )
        unknown_policies = sum(
            state == "unknown" for row in rows for state in row["policy_checks"].values()
        )
        scope_complete = bool(
            rows
            and not crawl_incomplete
            and not omitted
            and not duplicates
            and not unknown
            and not unknown_policies
            and any(row["url"] == self.start_url for row in rows)
            and all(row["snapshot_sha256"] is not None for row in rows)
        )
        data = {
            "profile": PROFILE,
            "origin": self.origin,
            "start_url": self.start_url,
            "policy_sha256": self.policy.sha256,
            "crawl_settings_sha256": self.settings_sha256,
            "scope_complete": scope_complete,
            "coverage": {
                "exported": len(rows),
                "omitted": omitted,
                "unknown_observations": unknown,
                "unknown_policy_checks": unknown_policies,
                "policy_violations": sum(
                    state == "violation" for row in rows for state in row["policy_checks"].values()
                ),
                "suppressed_observations": len(suppressed),
                "crawl_incomplete": crawl_incomplete,
            },
            "rows": rows,
        }
        kept = []
        for issue in issues:
            try:
                key = (_identity(issue.url)[0], issue.rule_id)
            except SeoError:
                kept.append(issue)
                continue
            if key not in suppressed:
                kept.append(issue)
        return {**data, "sha256": fingerprint(data)}, kept
