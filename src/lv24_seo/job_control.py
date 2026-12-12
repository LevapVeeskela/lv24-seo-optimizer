"""Shared job control operations. No implicit DB creation or migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from typing import Any

from lv24_seo.core.config import SeoConfig
from lv24_seo.core.envelope import ok
from lv24_seo.core.errors import INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError
from lv24_seo.job_executor import CrawlRequest, crawl_request, existing_db
from lv24_seo.store.job_ledger import JobLedger


def access_jobs(
    config: SeoConfig, action: Callable[[JobLedger], dict[str, Any]], *, write: bool = False
) -> dict[str, Any]:
    path = existing_db(config).resolve()
    try:
        with closing(
            sqlite3.connect(
                path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=1.0
            )
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if not write:
                conn.execute("PRAGMA query_only=ON")
            return action(JobLedger(conn))
    except sqlite3.Error as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="job ledger unavailable; inspect workspace"
        ) from exc


def queue_job(config: SeoConfig, start: str | None, max_urls: int) -> dict[str, Any]:
    request = crawl_request(config, start, max_urls)

    def action(ledger: JobLedger) -> dict[str, Any]:
        job, created = ledger.enqueue(request.digest)
        return ok({"job": job, "created": created, "network_started": False})

    return access_jobs(config, action, write=True)


def job_status(config: SeoConfig, job_id: int) -> dict[str, Any]:
    return access_jobs(config, lambda ledger: ledger.status(job_id))


def job_page(config: SeoConfig, limit: int, before_id: int | None) -> dict[str, Any]:
    page = access_jobs(config, lambda ledger: ledger.list_jobs(limit=limit, before_id=before_id))
    return ok(
        page,
        meta={
            "total": page["total"],
            "truncated": page["truncated"],
            "data_age_days": 0,
            "limitations": ["Current local snapshot; not a frozen inventory."],
        },
    )


def request_cancel(config: SeoConfig, job_id: int) -> dict[str, Any]:
    return ok({"job": access_jobs(config, lambda ledger: ledger.cancel(job_id), write=True)})


def prepare_run(config: SeoConfig, job_id: int, start: str | None, max_urls: int) -> CrawlRequest:
    request = crawl_request(config, start, max_urls)
    row = job_status(config, job_id)
    if row["state"] != "queued" or row["request_sha256"] != request.digest:
        raise SeoError(code=INVALID_INPUT, message="job not queued or request identity mismatch")
    return request


def recovery_inspection(config: SeoConfig, job_id: int) -> dict[str, Any]:
    return ok(
        access_jobs(config, lambda ledger: ledger.inspect_recovery(job_id)),
        meta={
            "limitations": [
                "Ledger snapshot only; not proof of worker termination.",
                "No release, replay or provider action authorized.",
            ]
        },
    )


def reconcile_interrupted(config: SeoConfig, job_id: int, expected_sha256: str) -> dict[str, Any]:
    return ok(
        access_jobs(
            config, lambda ledger: ledger.reconcile_failed(job_id, expected_sha256), write=True
        ),
        meta={
            "limitations": [
                "Local lifetime guard released; failed outcome recorded.",
                "No replay, network acquisition or success assertion.",
            ]
        },
    )


def archive_terminal_guard(config: SeoConfig, job_id: int, expected_sha256: str) -> dict[str, Any]:
    return ok(
        access_jobs(
            config,
            lambda ledger: ledger.archive_terminal_guard(job_id, expected_sha256),
            write=True,
        ),
        meta={
            "limitations": [
                "Trusted offline local workspace only; terminal bound guard retained, not deleted.",
                "No unbound file cleanup, recovery, replay or provider action.",
            ]
        },
    )
