"""Explicit bounded resource acquisition by a trusted parent, not a browser."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.fetcher import (
    DEFAULT_USER_AGENT,
    Fetcher,
    RobotsPolicy,
    is_allowed,
    parse_robots,
)
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_broker import (
    MAX_BUNDLE_BYTES,
    MAX_RESOURCE_BYTES,
    MAX_RESOURCES,
    ReplayBroker,
    _invalid,
    _origin,
)


def _robots(fetcher: Fetcher, origin: str) -> RobotsPolicy:
    url = origin + "/robots.txt"
    result = fetcher.fetch(url, allow_url=lambda target: target == url)
    if result.error or result.final_url != url or result.redirect_chain not in ([], [url]):
        raise _invalid("replay robots policy unavailable")
    if result.status in (404, 410):
        return RobotsPolicy(disallow=[], allow=[], sitemaps=[])
    if result.status != 200:
        raise _invalid("replay robots policy unavailable")
    try:
        text = result.body.decode("utf-8-sig")
    except UnicodeError as exc:
        raise _invalid("replay robots policy is not UTF-8") from exc
    return parse_robots(text, user_agent=DEFAULT_USER_AGENT)


def acquire_replay(
    root: str,
    resources: Sequence[tuple[str, str]],
    *,
    cancellation: CrawlCancellation | None = None,
) -> ReplayBroker:
    """Acquire a root-first explicit allowlist with a fresh public-only Fetcher."""
    return acquire_replay_with_receipt(root, resources, cancellation=cancellation)[0]


def acquire_replay_with_receipt(
    root: str,
    resources: Sequence[tuple[str, str]],
    *,
    cancellation: CrawlCancellation | None = None,
    root_snapshot: FetchResult | None = None,
) -> tuple[ReplayBroker, int]:
    """Return the broker and actual bounded parent HTTP attempt count."""
    origin = _origin(root)
    if not 1 <= len(resources) <= MAX_RESOURCES:
        raise _invalid("replay resource count exceeds budget")
    items = tuple(resources)
    if items[0] != (root, "document"):
        raise _invalid("replay root must be first")
    seen: set[str] = set()
    for url, kind in items:
        if (
            url in seen
            or _origin(url) != origin
            or (kind == "document") != (url == root)
            or kind not in {"document", "script", "stylesheet"}
        ):
            raise _invalid("invalid explicit replay resource")
        seen.add(url)

    acquired: list[tuple[FetchResult, str, str]] = []
    remaining = MAX_BUNDLE_BYTES
    if root_snapshot is not None:
        if root_snapshot.url != root:
            raise _invalid("crawl snapshot root identity mismatch")
        acquired.append((root_snapshot, "document", hashlib.sha256(root_snapshot.body).hexdigest()))
        ReplayBroker(root, acquired)
        remaining -= len(root_snapshot.body)
    with Fetcher(
        max_redirects=0,
        max_bytes=MAX_RESOURCE_BYTES,
        timeout=5.0,
        max_elapsed_seconds=10.0,
        allow_private=False,
        stateless=True,
    ) as fetcher:
        fetcher.limit_requests(len(items) + (0 if root_snapshot is not None else 1))
        if cancellation is not None:
            fetcher.set_cancellation(cancellation)
        policy = _robots(fetcher, origin)
        if policy.deferred or any(not is_allowed(policy, url) for url, _ in items):
            raise _invalid("replay robots policy unavailable or resource blocked")
        fetcher.politeness_delay = policy.crawl_delay or 0.0
        for url, kind in items[1:] if root_snapshot is not None else items:
            if remaining <= 0:
                raise _invalid("aggregate replay bundle exceeds byte budget")

            def allowed(target: str, expected: str = url) -> bool:
                return target == expected and is_allowed(policy, target)

            result = fetcher.fetch(
                url, allow_url=allowed, max_bytes=min(remaining, MAX_RESOURCE_BYTES)
            )
            acquired.append((result, kind, hashlib.sha256(result.body).hexdigest()))
            # Validate every acquired resource before issuing the next request.
            ReplayBroker(root, acquired)
            remaining -= len(result.body)
        request_count = fetcher.request_count
    return ReplayBroker(root, acquired), request_count
