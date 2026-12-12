"""Content-addressed local experiment protocol and result archive.

Not a trusted timestamp service or a writable workspace migration.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from lv24_seo.analysis.decay import _invalid
from lv24_seo.analysis.experiments import MAX_PROTOCOL_BYTES, _sha, load_protocol
from lv24_seo.analysis.page_policy import encoded
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import UPSTREAM_UNAVAILABLE, SeoError

MAX_RESULT_BYTES = 4_000_000


def _directory(path: Path) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise _invalid("experiment archive requires an existing trusted directory")
    return path.resolve()


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise _invalid("experiment archive requires a regular non-symlink file")
    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError as exc:
        raise _invalid("cannot read experiment archive file") from exc
    if len(raw) > limit:
        raise _invalid("experiment archive file exceeds byte limit")
    return raw


def _publish(directory: Path, name: str, raw: bytes, limit: int) -> bool:
    """Return True on creation, False on byte-identical idempotent retry."""
    dest = directory / name
    if os.path.lexists(dest):
        if _read(dest, limit) != raw:
            raise _invalid("experiment archive collision or changed artifact")
        return False
    try:
        with tempfile.TemporaryDirectory(prefix=".lv24-experiment-", dir=directory) as temp:
            staged = Path(temp) / "artifact"
            staged.write_bytes(raw)
            if os.name != "nt":
                staged.chmod(0o600)
            if _directory(directory) != directory:
                raise _invalid("experiment archive directory changed")
            try:
                os.link(staged, dest)
            except FileExistsError:
                if _read(dest, limit) != raw:
                    raise _invalid("experiment archive collision or changed artifact") from None
                return False
        return True
    except OSError as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE,
            message="cannot atomically publish experiment archive artifact",
        ) from exc


def registered_protocol(directory: Path, expected_sha256: str) -> Path:
    if not _sha(expected_sha256):
        raise _invalid("require exact lowercase protocol SHA-256")
    dest = _directory(directory) / f"protocol-{expected_sha256}.json"
    load_protocol(_read(dest, MAX_PROTOCOL_BYTES), expected_sha256)
    return dest


def archive_protocol(
    path: Path,
    directory: Path,
    *,
    expected_sha256: str,
    allow_write: bool = False,
) -> dict[str, Any]:
    raw = _read(path, MAX_PROTOCOL_BYTES)
    protocol = load_protocol(raw, expected_sha256)
    root = _directory(directory)
    name = f"protocol-{expected_sha256}.json"
    dest = root / name
    registered = os.path.lexists(dest)
    if registered and _read(dest, MAX_PROTOCOL_BYTES) != raw:
        raise _invalid("experiment archive collision or changed protocol")
    created = _publish(root, name, raw, MAX_PROTOCOL_BYTES) if allow_write else False
    return partial(
        {
            "profile": "local_experiment_protocol_archive_v1",
            "protocol_sha256": expected_sha256,
            "artifact_name": name,
            "dataset_id": protocol["dataset_id"],
            "declared_pairs": len(protocol["pairs"]),
            "created": created,
            "registered": registered or allow_write,
            "trusted_preregistration_timestamp": False,
            "automatic_actions_authorized": False,
        },
        meta={"total": len(protocol["pairs"]), "request_count": 0, "data_age_days": None},
        limitations=[
            "Exact bytes archived locally; no trusted timestamp or external attestation.",
            "Explicit write only, no overwrite, identical retries are idempotent.",
            "Hypothesis and URL identities may contain sensitive information.",
        ],
    )


def terminal_path(root: Path, sha: str) -> Path:
    if not _sha(sha):
        raise _invalid("require exact lowercase protocol SHA-256")
    return root / f"decision-{sha}.json"


@contextmanager
def experiment_write_lock(root: Path, sha: str) -> Iterator[None]:
    """Serialize cooperative writers; stale lock requires trusted manual recovery."""
    if not _sha(sha):
        raise _invalid("require exact lowercase protocol SHA-256")
    lock = root / f".experiment-{sha}.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        raise _invalid(
            "experiment write lock unavailable; inspect archive before recovery"
        ) from exc
    os.close(fd)
    try:
        yield
    finally:
        lock.unlink()


def result_identity(result: dict[str, Any]) -> tuple[bytes, str, str]:
    """Bind the exact canonical evaluation envelope, before adding any receipt."""
    if not result.get("ok") or result["data"].get("profile") not in {
        "paired_seo_experiment_v1",
        "paired_seo_experiment_v2",
    }:
        raise _invalid("require a valid paired experiment evaluation")
    protocol_sha256 = result["data"]["protocol_sha256"]
    if not _sha(protocol_sha256):
        raise _invalid("invalid result protocol SHA-256")
    raw = encoded(result)
    if len(raw) > MAX_RESULT_BYTES:
        raise _invalid("experiment result exceeds archive byte limit")
    digest = hashlib.sha256(raw).hexdigest()
    return raw, digest, f"result-{protocol_sha256}-{digest}.json"


def archive_result(
    directory: Path, result: dict[str, Any], *, expected_sha256: str | None = None
) -> dict[str, Any]:
    """Archive a successful evaluation, including valid inconclusive results."""
    raw, digest, name = result_identity(result)
    if expected_sha256 is not None and expected_sha256 != digest:
        raise _invalid("experiment result SHA-256 mismatch; preview again")
    protocol_sha256 = result["data"]["protocol_sha256"]
    root = _directory(directory)
    registered_protocol(root, protocol_sha256)
    with experiment_write_lock(root, protocol_sha256):
        registered_protocol(root, protocol_sha256)
        if os.path.lexists(terminal_path(root, protocol_sha256)):
            raise _invalid("experiment already has a terminal decision")
        created = _publish(root, name, raw, MAX_RESULT_BYTES)
    return {
        "profile": "local_experiment_result_archive_v1",
        "protocol_sha256": protocol_sha256,
        "result_sha256": digest,
        "artifact_name": name,
        "created": created,
        "trusted_preregistration_timestamp": False,
    }
