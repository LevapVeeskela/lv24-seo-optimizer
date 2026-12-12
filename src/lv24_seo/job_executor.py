"""Explicit foreground executor for one identity-bound, serial crawl.

No automatic retry, process spawning, or external side-effect replay.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any
from urllib.parse import urlsplit

from lv24_seo import __version__
from lv24_seo.composition import DB_FILENAME
from lv24_seo.core.config import SeoConfig, data_dir_path
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import CONFIG_INVALID, INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError
from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.services import SeoService
from lv24_seo.store import Store
from lv24_seo.store.job_ledger import JobClaim, JobLedger
from lv24_seo.store.worker_guard import new_worker_guard


@dataclass(frozen=True, slots=True)
class CrawlRequest:
    start: str
    max_urls: int
    digest: str


def crawl_request(config: SeoConfig, start: str | None, max_urls: int) -> CrawlRequest:
    url = (start if start is not None else config.project.base_url).strip()
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc
    except ValueError:
        valid = False
    if not valid or len(url) > 4096 or type(max_urls) is not int or not 1 <= max_urls <= 1000:
        raise SeoError(code=INVALID_INPUT, message="jobs need an HTTP(S) URL and 1..1000 pages")
    if not config.crawl.respect_robots:
        raise SeoError(code=CONFIG_INVALID, message="managed crawls require respect_robots")
    payload = {
        "profile": "serial-crawl-job-v1",
        "engine": __version__,
        "start": url,
        "max_urls": max_urls,
        "project": config.project.model_dump(mode="json"),
        "crawl": config.crawl.model_dump(mode="json"),
        "workspace": str(data_dir_path(config).resolve()),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return CrawlRequest(url, max_urls, hashlib.sha256(raw).hexdigest())


def existing_db(config: SeoConfig) -> Path:
    db = data_dir_path(config) / DB_FILENAME
    if not db.is_file():
        raise SeoError(
            code=CONFIG_INVALID, message="initialize the local workspace before using jobs"
        )
    return db


class LedgerCancellation(CrawlCancellation):
    """Poll through an independent connection on the serial crawl's owning thread."""

    def __init__(self, ledger: JobLedger, claim: JobClaim, stop: Event | None = None) -> None:
        super().__init__()
        self.ledger = ledger
        self.claim = claim
        self.stop = stop
        self.next_poll = 0.0
        self.next_heartbeat = 0.0
        self.monitor_failed = False
        self.last_checkpoint_phase: str | None = None
        self.next_checkpoint = 0.0

    @property
    def requested(self) -> bool:
        if super().requested:
            return True
        now = time.monotonic()
        if now < self.next_poll:
            return False
        self.next_poll = now + 0.25
        try:
            if self.stop is not None and self.stop.is_set():
                self.ledger.cancel_owned(self.claim)
                self.cancel()
                return True
            if now >= self.next_heartbeat:
                status = self.ledger.heartbeat(self.claim, lease_seconds=120)
                self.next_heartbeat = now + 5.0
            else:
                status = self.ledger.status(self.claim.job_id)
            if status["state"] == "cancel_requested":
                self.cancel()
            elif status["state"] != "running" or status["lease_expired"]:
                self.monitor_failed = True
                self.cancel()
        except Exception:
            # Never keep crawling without an observable claim.
            self.monitor_failed = True
            self.cancel()
        return super().requested

    def checkpoint(self, phase: str, observed_pages: int, http_requests: int) -> None:
        now = time.monotonic()
        if self.monitor_failed or (
            phase == self.last_checkpoint_phase and now < self.next_checkpoint
        ):
            return
        try:
            self.ledger.record_progress(self.claim, phase, observed_pages, http_requests)
            self.last_checkpoint_phase = phase
            self.next_checkpoint = now + 1.0
        except Exception:
            self.monitor_failed = True
            self.cancel()


def run_crawl_job(
    config: SeoConfig, job_id: int, request: CrawlRequest, *, stop: Event | None = None
) -> dict[str, Any]:
    """Return the actual crawl envelope with a terminal receipt after synchronous cleanup."""
    if request != crawl_request(config, request.start, request.max_urls):
        raise SeoError(code=INVALID_INPUT, message="execution request identity mismatch")
    db = existing_db(config)
    with (
        new_worker_guard(db, job_id) as guard,
        Store(db) as worker_store,
        Store(db) as monitor_store,
    ):
        service = SeoService(config, store=worker_store)
        ledger = JobLedger(monitor_store.conn)
        monitor_store.conn.execute("PRAGMA busy_timeout=1000")
        claim = ledger.claim(job_id, lease_seconds=120, expected_sha256=request.digest, guard=guard)
        token = LedgerCancellation(ledger, claim, stop)
        if token.requested:
            if token.monitor_failed:
                receipt = ledger.finish(claim, outcome="failed")
                raise SeoError(
                    code=UPSTREAM_UNAVAILABLE,
                    message="job monitor unavailable",
                    detail={"job": receipt},
                )
            receipt = ledger.finish(claim, outcome="cancelled")
            return partial(
                {"job": receipt},
                limitations=["Cancelled before crawl acquisition."],
                meta={"truncated": True},
                strict=True,
            )
        # Unexpected process loss or an escaping exception deliberately retains the claim.
        result = service.crawl_and_store(
            start_url=request.start,
            max_urls=request.max_urls,
            workers=1,
            cancellation=token,
            include_finding_observations=True,
            job_claim=claim,
        )
        data = result.get("data")
        summary = data.get("summary") if isinstance(data, dict) else None
        stopped = isinstance(summary, dict) and summary.get("cancelled") is True
        if token.monitor_failed:
            receipt = ledger.finish(claim, outcome="failed")
            raise SeoError(
                code=UPSTREAM_UNAVAILABLE,
                message="job monitor unavailable",
                detail={"job": receipt},
            )
        outcome = "failed" if not result.get("ok") else "cancelled" if stopped else "succeeded"
        receipt = ledger.finish(claim, outcome=outcome)
        result["meta"] = {**result.get("meta", {}), "job": receipt}
        if stopped:
            result["meta"]["truncated"] = True
            result["meta"]["strict"] = True
        return result
