"""Local SQLite lifetime locks for managed workers.

The guard remains locked until the synchronous executor and its stores unwind.
Never recreate a missing guard during recovery. No PID or lease alone is proof.
Requires a trusted local filesystem with SQLite locking; not shared/network storage.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from lv24_seo.core.errors import INVALID_INPUT, SeoError


def _invalid() -> SeoError:
    return SeoError(code=INVALID_INPUT, message="worker lifetime guard unavailable or still held")


def file_identity(path: Path) -> str:
    st = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not st.st_ino:
        raise _invalid()
    return f"{st.st_dev}:{st.st_ino}"


def _guard_path(db: Path, digest: str, *, create: bool) -> Path:
    db = db.resolve(strict=True)
    if str(db).startswith(("\\\\", "//")):
        raise _invalid()
    directory = db.parent / ("." + db.name + ".execution-guards")
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    if not directory.is_dir() or directory.resolve(strict=True) != directory:
        raise _invalid()
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise _invalid()
    return directory / (digest + ".sqlite3")


@dataclass(frozen=True, slots=True)
class WorkerGuard:
    token: str = field(repr=False)
    workspace_identity: str
    guard_identity: str

    @property
    def owner_sha256(self) -> str:
        return hashlib.sha256(self.token.encode()).hexdigest()


@contextmanager
def new_worker_guard(db: Path, job_id: int) -> Iterator[WorkerGuard]:
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    try:
        path = _guard_path(db, digest, create=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as conn:
            with conn:
                conn.execute("CREATE TABLE marker (job_id INTEGER, owner_sha256 TEXT)")
                conn.execute("INSERT INTO marker VALUES (?,?)", (job_id, digest))
            conn.execute("BEGIN IMMEDIATE")
            guard = WorkerGuard(token, file_identity(db.resolve()), file_identity(path))
            # The lock is held for the entire caller scope; connection closes on any unwind.
            yield guard
    except (OSError, sqlite3.Error) as exc:
        raise _invalid() from exc


@contextmanager
def released_worker_guard(
    db: Path, job_id: int, digest: str, workspace_identity: str, guard_identity: str
) -> Iterator[None]:
    try:
        path = _guard_path(db, digest, create=False)
        if (
            file_identity(db.resolve()) != workspace_identity
            or file_identity(path) != guard_identity
        ):
            raise _invalid()
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if (
                file_identity(path) != guard_identity
                or file_identity(db.resolve()) != workspace_identity
            ):
                raise _invalid()
            if conn.execute("SELECT job_id,owner_sha256 FROM marker").fetchall() != [
                (job_id, digest)
            ]:
                raise _invalid()
            # Keep the guard reserved throughout the ledger reconciliation transaction.
            yield
    except (OSError, sqlite3.Error) as exc:
        raise _invalid() from exc
