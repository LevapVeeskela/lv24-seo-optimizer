"""Bounded offline replay of explicitly approved resource bytes.

This is not a network fetcher or a browser sandbox. Never use an offline
replay decision as proof that a live browser cannot reach the network.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlsplit

from lv24_seo.analysis.fusion import normalize_page_origin
from lv24_seo.core.errors import INVALID_INPUT, SeoError
from lv24_seo.crawl.models import FetchResult

MAX_RESOURCES = 32
MAX_RESOURCE_BYTES = 500_000
MAX_BUNDLE_BYTES = 2_000_000
MAX_REQUESTS = 64
MAX_SERVED_BYTES = 4_000_000
_TYPES = {
    "document": frozenset({"text/html"}),
    "script": frozenset({"application/javascript", "text/javascript"}),
    "stylesheet": frozenset({"text/css"}),
}
_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
    "frame-src 'none'; worker-src 'none'; connect-src 'none'; object-src 'none'"
)


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


def _origin(url: str) -> str:
    if (
        not isinstance(url, str)
        or not 1 <= len(url) <= 4096
        or not url.startswith(("https://", "http://"))
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
        or "\\" in url
        or "#" in url
    ):
        raise _invalid("ambiguous replay URL")
    try:
        parts = urlsplit(url)
        if not parts.path.startswith("/"):
            raise ValueError("explicit path required")
        return normalize_page_origin(f"{parts.scheme}://{parts.netloc}")
    except ValueError as exc:
        raise _invalid("invalid replay URL origin") from exc


@dataclass(frozen=True, slots=True)
class ReplayResponse:
    content_type: str
    body: bytes

    def headers(self) -> dict[str, str]:
        # Never forward cookies, location, auth, encoding or upstream transport headers.
        return {
            "Content-Type": self.content_type,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": _CSP,
        }


@dataclass(frozen=True, slots=True)
class ReplayDecision:
    reason: str
    response: ReplayResponse | None = None


class ReplayBroker:
    """One bounded session, exact URL/type matches, no fetch-on-miss."""

    def __init__(self, root: str, resources: Sequence[tuple[FetchResult, str, str]]) -> None:
        origin = _origin(root)
        if not 1 <= len(resources) <= MAX_RESOURCES:
            raise _invalid("replay resource count exceeds budget")
        approved: dict[str, tuple[str, ReplayResponse]] = {}
        total = 0
        for result, kind, expected_sha in resources:
            if (
                kind not in _TYPES
                or result.url in approved
                or _origin(result.url) != origin
                or (kind == "document") != (result.url == root)
                or result.status != 200
                or result.error is not None
                or result.final_url != result.url
                or result.redirect_chain not in ([], [result.url])
                or result.downgraded
            ):
                raise _invalid("unapproved replay resource identity or HTTP outcome")
            body = result.body
            if type(body) is not bytes or not 1 <= len(body) <= MAX_RESOURCE_BYTES:
                raise _invalid("replay resource body exceeds budget or is empty")
            total += len(body)
            if total > MAX_BUNDLE_BYTES:
                raise _invalid("aggregate replay bundle exceeds byte budget")
            if hashlib.sha256(body).hexdigest() != expected_sha:
                raise _invalid("replay resource SHA-256 mismatch")
            types = [v for k, v in result.headers.items() if k.lower() == "content-type"]
            if len(types) != 1 or not isinstance(types[0], str):
                raise _invalid("missing or ambiguous replay Content-Type")
            media, *params = [part.strip().lower() for part in types[0].split(";")]
            if media not in _TYPES[kind] or params not in (
                [],
                ["charset=utf-8"],
                ['charset="utf-8"'],
            ):
                raise _invalid("unapproved replay MIME type or charset")
            try:
                body.decode("utf-8")
            except UnicodeError as exc:
                raise _invalid("replay requires UTF-8 bytes") from exc
            approved[result.url] = (kind, ReplayResponse(media + "; charset=utf-8", body))
        if root not in approved:
            raise _invalid("replay root document missing")
        self._root = root
        self._approved = approved
        self._lock = Lock()
        self._attempts = 0
        self._served_bytes = 0
        self._denied = False

    @property
    def root(self) -> str:
        return self._root

    @property
    def root_html(self) -> bytes:
        """Immutable approved root bytes; reading does not consume replay budget."""
        return self._approved[self._root][1].body

    @property
    def incomplete(self) -> bool:
        with self._lock:
            return self._denied

    def decide(
        self,
        *,
        method: str,
        url: str,
        resource_type: str,
        main_frame: bool,
        navigation: object,
    ) -> ReplayDecision:
        with self._lock:
            if self._attempts >= MAX_REQUESTS:
                return self._refuse("request_budget")
            self._attempts += 1
            if (
                method != "GET"
                or main_frame is not True
                or not isinstance(url, str)
                or len(url) > 4096
                or not isinstance(resource_type, str)
            ):
                return self._refuse("method_or_frame")
            if type(navigation) is not bool:
                return self._refuse("navigation")
            if navigation != (resource_type == "document") or (navigation and url != self._root):
                return self._refuse("navigation")
            entry = self._approved.get(url)
            if entry is None or entry[0] != resource_type:
                return self._refuse("unapproved_resource")
            response = entry[1]
            if self._served_bytes + len(response.body) > MAX_SERVED_BYTES:
                return self._refuse("byte_budget")
            self._served_bytes += len(response.body)
            return ReplayDecision("approved", response)

    def _refuse(self, reason: str) -> ReplayDecision:
        self._denied = True
        return ReplayDecision(reason)
