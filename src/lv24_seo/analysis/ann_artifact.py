"""Hash-bound persistent sign sketches, with exact vectors kept separate."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from lv24_seo.analysis.ann import _signature
from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.page_policy import encoded

PROFILE = "knowledge_sign_sketch_v1"
MAX_BYTES = 3_000_000
_SHA = re.compile(r"[a-f0-9]{64}")


def _path(manifest: Path, path: Path) -> Path:
    root = manifest.resolve().parent
    if (
        path.parent.resolve() != root
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}\.json", path.name)
        or path.stem.upper()
        in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *(f"COM{i}" for i in range(10)),
            *(f"LPT{i}" for i in range(10)),
        }
        or path.is_symlink()
        or path.resolve().parent != root
    ):
        raise _invalid("ANN artifact must be a regular named JSON file beside manifest")
    return root / path.name


def build_sketch(
    manifest: Path,
    path: Path,
    manifest_sha: str,
    model: str,
    rows: list[tuple[str, list[float]]],
    *,
    allow_write: bool,
    expected_sha: str | None,
) -> dict[str, Any]:
    dest = _path(manifest, path)
    if os.path.lexists(dest):
        raise _invalid("ANN artifact destination already exists")
    dimensions = len(rows[0][1])
    payload = {
        "profile": PROFILE,
        "manifest_sha256": manifest_sha,
        "model": model,
        "dimensions": dimensions,
        "ids": [ident for ident, _ in rows],
        "signatures": [
            _signature(v).to_bytes((dimensions + 7) // 8, "little").hex() for _, v in rows
        ],
    }
    raw = encoded(payload)
    digest = hashlib.sha256(raw).hexdigest()
    if len(raw) > MAX_BYTES:
        raise _invalid("ANN artifact byte budget exceeded")
    if (allow_write and expected_sha != digest) or (
        expected_sha is not None and expected_sha != digest
    ):
        raise _invalid("ANN artifact SHA-256 mismatch; preview first")
    if allow_write:
        with tempfile.TemporaryDirectory(prefix=".lv24-ann-", dir=dest.parent) as tmp:
            staged = Path(tmp) / "sketch.json"
            staged.write_bytes(raw)
            if os.name != "nt":
                staged.chmod(0o600)
            if _path(manifest, path) != dest:
                raise _invalid("ANN destination changed")
            os.link(staged, dest)
    return {
        "profile": PROFILE,
        "manifest_sha256": manifest_sha,
        "model": model,
        "dimensions": dimensions,
        "node_count": len(rows),
        "artifact_sha256": digest,
        "artifact_bytes": len(raw),
        "created": allow_write,
        "model_promotion_authorized": False,
    }


def load_sketch(
    manifest: Path,
    path: Path,
    expected_sha: str,
    manifest_sha: str,
    model: str,
    rows: list[tuple[str, list[float]]],
) -> list[int]:
    dest = _path(manifest, path)
    if not isinstance(expected_sha, str) or not _SHA.fullmatch(expected_sha):
        raise _invalid("require exact ANN artifact SHA-256")
    if not dest.is_file():
        raise _invalid("ANN artifact unavailable")
    with dest.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise _invalid("ANN artifact size or SHA-256 mismatch")
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
        dimensions = len(rows[0][1])
        if (
            not isinstance(data, dict)
            or set(data)
            != {"profile", "manifest_sha256", "model", "dimensions", "ids", "signatures"}
            or raw != encoded(data)
            or data["profile"] != PROFILE
            or data["manifest_sha256"] != manifest_sha
            or data["model"] != model
            or type(data["dimensions"]) is not int
            or data["dimensions"] != dimensions
            or data["ids"] != [ident for ident, _ in rows]
            or not isinstance(data["signatures"], list)
            or len(data["signatures"]) != len(rows)
        ):
            raise ValueError("identity")
        result = []
        for signature in data["signatures"]:
            if not isinstance(signature, str) or len(signature) != ((dimensions + 7) // 8) * 2:
                raise ValueError("signature length")
            packed = bytes.fromhex(signature)
            number = int.from_bytes(packed, "little")
            if packed.hex() != signature or number.bit_length() > dimensions:
                raise ValueError("signature shape")
            result.append(number)
        return result
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise _invalid("invalid ANN artifact identity or signature structure") from exc
