"""Static image inventory observes declarations, not downloaded image properties."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lv24_seo.analysis.regression import MAX_BYTES, DocumentGuard, read_html_snapshot
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, SeoError

MAX_ITEMS = 500
_FORMATS = {
    "avif": "avif",
    "webp": "webp",
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "png": "png",
    "gif": "gif",
    "svg": "svg",
    "ico": "ico",
    "bmp": "bmp",
    "tif": "tiff",
    "tiff": "tiff",
}
_MIME = frozenset(
    {
        "image/avif",
        "image/webp",
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/svg+xml",
        "image/x-icon",
        "image/bmp",
        "image/tiff",
    }
)
_INACTIVE = frozenset({"template", "noscript", "svg", "math", "head"})


def _presence(attrs: dict[str, str | None], name: str) -> str:
    if name not in attrs:
        return "absent"
    return "present" if (attrs[name] or "").strip() else "empty"


def _dimension(attrs: dict[str, str | None], name: str) -> dict[str, Any]:
    if name not in attrs:
        return {"state": "absent", "value": None}
    text = (attrs[name] or "").strip(" \t\r\n\f")
    if not re.fullmatch(r"[0-9]{1,9}", text):
        return {"state": "invalid_or_out_of_scope", "value": None}
    value = int(text)
    return {"state": "positive" if value else "zero", "value": value}


def _token(attrs: dict[str, str | None], name: str, allowed: set[str]) -> str:
    if name not in attrs:
        return "absent"
    value = (attrs[name] or "").lower()
    return value if value in allowed else "invalid"


def _format_hint(src: str) -> str:
    if not src or "\\" in src or any(ord(c) < 32 or c.isspace() for c in src):
        return "unknown"
    try:
        parts = urlsplit(src)
        if parts.scheme not in {"", "http", "https"} or parts.username is not None:
            return "unknown"
        name = parts.path.rsplit("/", 1)[-1]
        if "." not in name:
            return "unknown"
        return _FORMATS.get(name.rsplit(".", 1)[-1].lower(), "unknown")
    except ValueError:
        return "unknown"


class _Inventory(DocumentGuard):
    def __init__(self) -> None:
        super().__init__()
        self.images: list[dict[str, Any]] = []
        self.sources: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        inactive = any(name in _INACTIVE for name in self.stack)
        in_picture = bool(self.stack and self.stack[-1] == "picture")
        super().handle_starttag(tag, attrs)
        if self.invalid or inactive or (tag != "img" and not (tag == "source" and in_picture)):
            return
        if len(self.images) + len(self.sources) >= MAX_ITEMS:
            self.invalid = True
            return
        attr = dict(attrs)
        if len(attr) != len(attrs):
            self.invalid = True
            return
        if tag == "source":
            mime = (attr.get("type") or "").lower()
            self.sources.append(
                {
                    "ordinal": len(self.sources) + 1,
                    "type_hint": mime if mime in _MIME else "unknown",
                    "srcset": _presence(attr, "srcset"),
                    "sizes": _presence(attr, "sizes"),
                    "media": _presence(attr, "media"),
                }
            )
            return
        loading = _token(attr, "loading", {"lazy", "eager"})
        priority = _token(attr, "fetchpriority", {"high", "low", "auto"})
        self.images.append(
            {
                "ordinal": len(self.images) + 1,
                "width": _dimension(attr, "width"),
                "height": _dimension(attr, "height"),
                "alt": _presence(attr, "alt"),
                "src": _presence(attr, "src"),
                "format_hint": _format_hint((attr.get("src") or "").strip()),
                "srcset": _presence(attr, "srcset"),
                "sizes": _presence(attr, "sizes"),
                "picture_child": in_picture,
                "loading": loading,
                "fetchpriority": priority,
                "loading_conflict": loading == "lazy" and priority == "high",
                "actual_width": None,
                "actual_height": None,
                "asset_bytes": None,
            }
        )


def inspect_images(raw: bytes, *, strict: bool = False) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise SeoError(code=INVALID_INPUT, message="HTML snapshot exceeds 500000 byte limit")
    try:
        html = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise SeoError(code=INVALID_INPUT, message="expected UTF-8 HTML snapshot") from exc
    inventory = _Inventory()
    try:
        inventory.feed(html)
        inventory.close()
    except (ValueError, AssertionError, RecursionError):
        inventory.invalid = True
    complete = inventory.complete
    images = inventory.images if complete else None
    sources = inventory.sources if complete else None
    counts = None
    if images is not None and sources is not None:
        counts = {
            "images": len(images),
            "picture_sources": len(sources),
            "missing_alt": sum(row["alt"] == "absent" for row in images),
            "empty_alt": sum(row["alt"] == "empty" for row in images),
            "without_positive_dimensions": sum(
                row["width"]["state"] != "positive" or row["height"]["state"] != "positive"
                for row in images
            ),
            "srcset_present": sum(row["srcset"] == "present" for row in images),
            "loading_conflicts": sum(row["loading_conflict"] for row in images),
        }
    return partial(
        {
            "profile": "static_image_inventory_v1",
            "state": "observed" if complete else "unknown",
            "counts": counts,
            "images": images,
            "picture_sources": sources,
            "asset_measurements": "not_performed",
        },
        meta={
            "source": "local_html_snapshot",
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_bytes": len(raw),
            "request_count": 0,
            "total": (
                len(images) + len(sources) if images is not None and sources is not None else None
            ),
            "truncated": not complete,
            "complete": complete,
            "data_age_days": None,
        },
        limitations=[
            "Explicit static img and direct picture/source declarations only; no rendered DOM.",
            "Format hints are URL suffixes or declared MIME types, not verified file formats.",
            "Srcset and sizes presence is not syntax validation or responsive selection.",
            "Declared dimensions are not intrinsic image size or rendered layout.",
            "No asset fetch, weight, LCP, CLS, accessibility or ranking measurement.",
            "Malformed structure, duplicate image/source attributes or item cap yields unknown.",
            "No source URLs, alt text or other raw attribute values are returned.",
        ],
        strict=strict,
    )


def inspect_image_file(path: Path, *, strict: bool = False) -> dict[str, Any]:
    return inspect_images(read_html_snapshot(path), strict=strict)
