"""Explicit foreground job commands; no detached worker or automatic retry."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

import typer

from lv24_seo.cli import emit, run_envelope
from lv24_seo.core.config import SeoConfig, load_config
from lv24_seo.core.envelope import ok
from lv24_seo.core.errors import INVALID_INPUT, WRITE_DISABLED, SeoError
from lv24_seo.job_executor import crawl_request, existing_db, run_crawl_job
from lv24_seo.store.db import connect
from lv24_seo.store.job_ledger import JobLedger

job_app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="Manage explicitly queued serial crawl jobs."
)


def _emit(action: Callable[[], dict[str, Any]], as_json: bool) -> None:
    payload = run_envelope(action)
    data = payload.get("data", {})
    receipt = data.get("job", {}) if isinstance(data, dict) else {}
    if not receipt:
        receipt = payload.get("meta", {}).get("job", {})
    lines = [f"Job {receipt['id']}: {receipt['state']}"] if receipt else []
    emit(payload, as_json=as_json, lines=lines)


def _read(config: SeoConfig, action: Callable[[JobLedger], dict[str, Any]]) -> dict[str, Any]:
    with closing(
        sqlite3.connect(existing_db(config).resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
    ) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return action(JobLedger(conn))


def _read_status(config: SeoConfig, job_id: int) -> dict[str, Any]:
    return _read(config, lambda ledger: ledger.status(job_id))


@job_app.command("list")
def list_jobs(
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 50,
    before_id: Annotated[int | None, typer.Option("--before-id", min=1)] = None,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Read a bounded descending page of execution history."""

    def action() -> dict[str, Any]:
        page = _read(
            load_config(config_path),
            lambda ledger: ledger.list_jobs(limit=limit, before_id=before_id),
        )
        return ok(
            page,
            meta={
                "total": page["total"],
                "truncated": page["truncated"],
                "data_age_days": 0,
                "limitations": ["Current local snapshot; not a frozen inventory."],
            },
        )

    payload = run_envelope(action)
    lines = [f"Job {row['id']}: {row['state']}" for row in payload.get("data", {}).get("jobs", [])]
    emit(payload, as_json=as_json, lines=lines)


@job_app.command("start")
def start_job(
    start: Annotated[str | None, typer.Option("--start")] = None,
    max_urls: Annotated[int, typer.Option("--max-urls", min=1, max=1000)] = 100,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Queue an exact request without performing network acquisition."""

    def action() -> dict[str, Any]:
        config = load_config(config_path)
        request = crawl_request(config, start, max_urls)
        with closing(connect(existing_db(config))) as conn:
            job, created = JobLedger(conn).enqueue(request.digest)
        return ok({"job": job, "created": created, "network_started": False})

    _emit(action, as_json)


@job_app.command("status")
def status_job(
    job_id: Annotated[int, typer.Argument(min=1)],
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Read the durable job state without opening a writable database."""
    _emit(lambda: ok({"job": _read_status(load_config(config_path), job_id)}), as_json)


@job_app.command("cancel")
def cancel_job(
    job_id: Annotated[int, typer.Argument(min=1)],
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Request cooperative cancellation; running does not mean stopped."""

    def action() -> dict[str, Any]:
        config = load_config(config_path)
        with closing(connect(existing_db(config))) as conn:
            job = JobLedger(conn).cancel(job_id)
        return ok({"job": job})

    _emit(action, as_json)


@job_app.command("run")
def run_job(
    job_id: Annotated[int, typer.Argument(min=1)],
    start: Annotated[str | None, typer.Option("--start")] = None,
    max_urls: Annotated[int, typer.Option("--max-urls", min=1, max=1000)] = 100,
    allow_network: Annotated[bool, typer.Option("--allow-network")] = False,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run one queued job in the foreground with the exact original inputs."""

    def action() -> dict[str, Any]:
        if not allow_network:
            raise SeoError(code=WRITE_DISABLED, message="job run requires --allow-network")
        config = load_config(config_path)
        request = crawl_request(config, start, max_urls)
        row = _read_status(config, job_id)
        if row["state"] != "queued" or row["request_sha256"] != request.digest:
            raise SeoError(
                code=INVALID_INPUT, message="job not queued or request identity mismatch"
            )
        return run_crawl_job(config, job_id, request)

    _emit(action, as_json)
