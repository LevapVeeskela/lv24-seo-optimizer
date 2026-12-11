"""Load a bounded, hash-bound local replay bundle; never acquire HTTP resources."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
from pathlib import Path

from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_broker import (
    MAX_BUNDLE_BYTES,
    MAX_RESOURCE_BYTES,
    MAX_RESOURCES,
    ReplayBroker,
    _invalid,
    _origin,
)
from lv24_seo.crawl.render_ipc import _unique_pairs

MAX_MANIFEST_BYTES = 256_000
_SHA = re.compile(r"[a-f0-9]{64}")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}\.(?:json|html|js|css)")
_MEDIA = {
    "document": ("html", "text/html"),
    "script": ("js", "text/javascript"),
    "stylesheet": ("css", "text/css"),
}


def _flag(name: str) -> int:
    value = getattr(os, name, None)
    if type(value) is not int:
        raise _invalid("offline replay requires Linux file guards")
    return value


def _read(directory: int, name: str, limit: int, digest: str) -> bytes:
    if not _NAME.fullmatch(name) or not _SHA.fullmatch(digest):
        raise _invalid("invalid replay artifact name or digest")
    # Linux-only, opened relative to a pinned directory. No symlinks, FIFO waits,
    # devices, traversal or read beyond the explicit byte ceiling.
    # O_PATH pins the inode without opening a device or FIFO for I/O.
    # Only after verifying a regular file do we open that exact descriptor.
    fd = os.open(name, _flag("O_PATH") | _flag("O_NOFOLLOW"), dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= limit:
            raise _invalid("replay artifact is not a bounded regular file")
        with open(f"/proc/self/fd/{fd}", "rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit or hashlib.sha256(raw).hexdigest() != digest:
            raise _invalid("replay artifact size or SHA-256 mismatch")
        return raw
    finally:
        os.close(fd)


def load_bundle(
    manifest: Path, digest: str, *, cancellation: CrawlCancellation
) -> tuple[ReplayBroker, int]:
    """Verify every byte before starting Chromium. Linux only; caller selects directory."""
    if (
        platform.system() != "Linux"
        or not all(hasattr(os, flag) for flag in ("O_PATH", "O_NOFOLLOW", "O_DIRECTORY"))
        or os.open not in os.supports_dir_fd
    ):
        raise _invalid("offline replay requires Linux file guards")
    try:
        directory = os.open(
            manifest.parent, os.O_RDONLY | _flag("O_DIRECTORY") | _flag("O_NOFOLLOW")
        )
        try:
            if cancellation.requested:
                raise _invalid("isolated replay cancelled before bundle read")
            if not manifest.name.endswith(".json"):
                raise _invalid("expected replay manifest JSON")
            raw = _read(directory, manifest.name, MAX_MANIFEST_BYTES, digest)
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
            if (
                not isinstance(data, dict)
                or set(data) != {"version", "root", "resources"}
                or type(data["version"]) is not int
                or data["version"] != 1
                or not isinstance(data["root"], str)
                or not isinstance(data["resources"], list)
                or not 1 <= len(data["resources"]) <= MAX_RESOURCES
            ):
                raise _invalid("invalid replay manifest schema")
            root = data["root"]
            origin = _origin(root)
            rows = data["resources"]
            seen: set[str] = set()
            urls: set[str] = set()
            for i, row in enumerate(rows):
                if (
                    not isinstance(row, dict)
                    or set(row) != {"url", "kind", "file", "sha256"}
                    or not all(isinstance(v, str) for v in row.values())
                    or row["kind"] not in _MEDIA
                    or not _NAME.fullmatch(row["file"])
                    or not row["file"].endswith("." + _MEDIA[row["kind"]][0])
                    or not _SHA.fullmatch(row["sha256"])
                    or row["file"].lower() in seen
                    or row["url"] in urls
                    or _origin(row["url"]) != origin
                    or (row["kind"] == "document") != (i == 0)
                    or (row["url"] == root) != (i == 0)
                ):
                    raise _invalid("invalid or duplicate replay manifest resource")
                seen.add(row["file"].lower())
                urls.add(row["url"])
            items: list[tuple[FetchResult, str, str]] = []
            remaining = MAX_BUNDLE_BYTES
            for row in rows:
                if cancellation.requested:
                    raise _invalid("isolated replay cancelled during bundle read")
                body = _read(
                    directory, row["file"], min(remaining, MAX_RESOURCE_BYTES), row["sha256"]
                )
                remaining -= len(body)
                items.append(
                    (
                        FetchResult(
                            row["url"],
                            200,
                            row["url"],
                            {"Content-Type": _MEDIA[row["kind"]][1]},
                            body,
                        ),
                        row["kind"],
                        row["sha256"],
                    )
                )
            return ReplayBroker(root, items), len(items)
        finally:
            os.close(directory)
    except (OSError, ValueError, RecursionError, TypeError) as exc:
        raise _invalid("invalid or unavailable offline replay bundle") from exc
