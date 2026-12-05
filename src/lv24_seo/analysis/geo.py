"""Read-only static policy observations, inspired by agentic-seo's policy matrix."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.fetcher import DEFAULT_USER_AGENT, Fetcher, is_allowed, parse_robots
from lv24_seo.crawl.models import FetchResult

AGENTS = (
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "PerplexityBot",
    "Perplexity-User",
    "Google-Extended",
    "Applebot-Extended",
    "CCBot",
    "Bytespider",
    "Amazonbot",
)
PATHS = ("/", "/llms.txt", "/sitemap.xml")
MAX_BYTES = 500_000


def same_origin(url: str, origin: str) -> bool:
    try:
        parts = urlsplit(url)
        return normalize_page_origin(f"{parts.scheme}://{parts.netloc}") == origin
    except ValueError:
        return False


def _text(result: FetchResult) -> str | None:
    if result.error or result.status != 200 or len(result.body) > MAX_BYTES:
        return None
    mime = (
        next((v for k, v in result.headers.items() if k.lower() == "content-type"), "")
        .split(";", 1)[0]
        .strip()
        .lower()
    )
    if mime not in {"text/plain", "text/markdown", "text/x-markdown"}:
        return None
    try:
        return result.body.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _state(result: FetchResult) -> str:
    if not result.error and result.status in {404, 410}:
        return "absent"
    return "observed" if _text(result) is not None else "unknown"


def _llms(result: FetchResult) -> dict[str, Any]:
    text = _text(result)
    lines = text.splitlines() if text is not None else []
    first = next((line.strip() for line in lines if line.strip()), "")
    return {
        "state": _state(result),
        "http_status": result.status or None,
        "fetched_at": result.fetched_at,
        "heading_present": bool(re.match(r"^#\s+\S", first)) if text is not None else None,
        "section_count": sum(bool(re.match(r"^##\s+\S", line)) for line in lines)
        if text is not None
        else None,
        "list_link_count": sum(
            bool(re.match(r"^\s*[-*+]\s+\[[^\]\n]+\]\([^\n)]+\)", line)) for line in lines
        )
        if text is not None
        else None,
    }


def observe_robots(origin: str, fetcher: Fetcher) -> tuple[FetchResult, str, str]:
    """Fetch one same-origin robots policy with conservative unknown states."""
    robots = fetcher.fetch(
        origin + "/robots.txt", allow_url=lambda u: same_origin(u, origin), max_bytes=MAX_BYTES
    )
    state = _state(robots)
    body = _text(robots) or ""
    # A nonempty response with no recognizable robots records may be a soft error.
    meaningful = [line.split("#", 1)[0].strip() for line in body.splitlines()]
    if (
        state == "observed"
        and any(meaningful)
        and not re.search(r"(?im)^\s*(?:user-agent|sitemap)\s*:", body)
    ):
        state = "unknown"
    return robots, state, body


def inspect_geo(
    site: str, *, fetcher: Fetcher | None = None, strict: bool = False
) -> dict[str, Any]:
    """Observe a fixed set of policy tokens; never impersonate a bot."""
    try:
        origin = normalize_page_origin(site)
    except ValueError as exc:
        raise SeoError(
            code=INVALID_INPUT, message="site must be an absolute HTTP(S) origin"
        ) from exc
    if fetcher is None:
        with Fetcher(max_bytes=MAX_BYTES) as owned:
            return inspect_geo(origin, fetcher=owned, strict=strict)
    requests_before = fetcher.request_count
    robots, state, body = observe_robots(origin, fetcher)
    rows = []
    for agent in AGENTS:
        policy = parse_robots(body, user_agent=agent)
        rows.append(
            {
                "agent": agent,
                "paths": {
                    path: "unknown"
                    if state == "unknown"
                    else "allowed"
                    if is_allowed(policy, path)
                    else "disallowed"
                    for path in PATHS
                },
            }
        )
    llms: dict[str, Any] = {
        "state": "not_attempted",
        "http_status": None,
        "fetched_at": None,
        "heading_present": None,
        "section_count": None,
        "list_link_count": None,
    }
    own = parse_robots(body, user_agent=DEFAULT_USER_AGENT)
    # Do not silently shorten a requested delay or sleep indefinitely.
    if state != "unknown" and is_allowed(own, "/llms.txt") and (own.crawl_delay or 0) <= 5:
        fetcher.politeness_delay = max(fetcher.politeness_delay, own.crawl_delay or 0)
        llms = _llms(
            fetcher.fetch(
                origin + "/llms.txt",
                allow_url=lambda u: same_origin(u, origin) and is_allowed(own, u),
                max_bytes=MAX_BYTES,
            )
        )
    incomplete = state == "unknown" or llms["state"] in {"unknown", "not_attempted"}
    limits = [
        "Fixed agent/path sample; policy is not proof of actual access, indexing or citation.",
        "Optional llms.txt convention; structural counts are not a ranking or quality score.",
        "Static UTF-8 only; no link traversal or browser rendering.",
    ]
    if incomplete:
        limits.append("Unavailable, unsupported or disallowed evidence remains incomplete.")
    return partial(
        {
            "origin": origin,
            "robots": {
                "state": state,
                "http_status": robots.status or None,
                "fetched_at": robots.fetched_at,
            },
            "llms_txt": llms,
            "agents": rows,
        },
        limitations=limits,
        strict=strict,
        meta={
            "total": len(rows),
            "truncated": incomplete,
            "complete": not incomplete,
            "data_age_days": 0 if state != "unknown" else None,
            "request_count": fetcher.request_count - requests_before,
        },
    )
