"""Explicit foreground job commands; no detached worker or automatic retry."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from lv24_seo.cli import emit, run_envelope
from lv24_seo.core.config import load_config
from lv24_seo.core.envelope import ok
from lv24_seo.core.errors import WRITE_DISABLED, SeoError
from lv24_seo.job_control import (
    archive_terminal_guard,
    job_page,
    job_status,
    prepare_run,
    queue_job,
    reconcile_interrupted,
    recovery_inspection,
    request_cancel,
)
from lv24_seo.job_executor import run_crawl_job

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


@job_app.command("list")
def list_jobs(
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 50,
    before_id: Annotated[int | None, typer.Option("--before-id", min=1)] = None,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Read a bounded descending page of execution history."""

    def action() -> dict[str, Any]:
        return job_page(load_config(config_path), limit, before_id)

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
        return queue_job(load_config(config_path), start, max_urls)

    _emit(action, as_json)


@job_app.command("status")
def status_job(
    job_id: Annotated[int, typer.Argument(min=1)],
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Read the durable job state without opening a writable database."""
    _emit(lambda: ok({"job": job_status(load_config(config_path), job_id)}), as_json)


@job_app.command("cancel")
def cancel_job(
    job_id: Annotated[int, typer.Argument(min=1)],
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Request cooperative cancellation; running does not mean stopped."""

    def action() -> dict[str, Any]:
        return request_cancel(load_config(config_path), job_id)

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
        request = prepare_run(config, job_id, start, max_urls)
        return run_crawl_job(config, job_id, request)

    _emit(action, as_json)


@job_app.command("recover-inspect")
def inspect_recovery(
    job_id: Annotated[int, typer.Argument(min=1)],
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inspect held identity and committed evidence without releasing or replaying."""
    payload = run_envelope(lambda: recovery_inspection(load_config(config_path), job_id))
    data = payload.get("data", {})
    lines = (
        [str(data.get("disposition", "")), "Replay is not authorized."] if payload.get("ok") else []
    )
    emit(payload, as_json=as_json, lines=lines)


@job_app.command("recover-failed")
def recover_failed(
    job_id: Annotated[int, typer.Argument(min=1)],
    expected_sha256: Annotated[str, typer.Option("--request-sha256")],
    confirm_local: Annotated[bool, typer.Option("--confirm-local-interrupted")] = False,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Resolve an expired guarded job as failed, only on trusted local storage."""

    def action() -> dict[str, Any]:
        if not confirm_local:
            raise SeoError(
                code=WRITE_DISABLED, message="recovery requires --confirm-local-interrupted"
            )
        return reconcile_interrupted(load_config(config_path), job_id, expected_sha256)

    _emit(action, as_json)


@job_app.command("guard-archive")
def guard_archive(
    job_id: Annotated[int, typer.Argument(min=1)],
    expected_sha256: Annotated[str, typer.Option("--request-sha256")],
    confirm_local_offline: Annotated[bool, typer.Option("--confirm-local-offline")] = False,
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Retain an exact released terminal guard; requires exclusive offline local maintenance."""

    def action() -> dict[str, Any]:
        if not confirm_local_offline:
            raise SeoError(
                code=WRITE_DISABLED, message="guard archive requires --confirm-local-offline"
            )
        return archive_terminal_guard(load_config(config_path), job_id, expected_sha256)

    _emit(action, as_json)
