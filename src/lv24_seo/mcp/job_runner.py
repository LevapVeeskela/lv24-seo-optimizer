"""Session-owned bounded managed crawl runner, no detached queue or retries."""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Lock
from typing import Any

from lv24_seo.core.config import SeoConfig, data_dir_path
from lv24_seo.core.envelope import ok
from lv24_seo.core.errors import UPSTREAM_UNAVAILABLE, WRITE_DISABLED, SeoError
from lv24_seo.job_control import prepare_run
from lv24_seo.job_executor import run_crawl_job

logger = logging.getLogger(__name__)


class ManagedJobRunner:
    """One accepted execution at a time per MCP server; ledger is authoritative."""

    def __init__(self, config: SeoConfig) -> None:
        self.config = config.model_copy(deep=True)
        self.config.storage.data_dir = data_dir_path(config).resolve()
        self._lock = Lock()
        self._stop = Event()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="seo-managed-job")
        self._future: Future[dict[str, Any]] | None = None
        self._closed = False

    def launch(
        self, job_id: int, start: str | None, max_urls: int, *, allow_network: bool = False
    ) -> dict[str, Any]:
        if allow_network is not True:
            raise SeoError(code=WRITE_DISABLED, message="job run requires allow_network=true")
        with self._lock:
            if self._closed:
                raise SeoError(code=UPSTREAM_UNAVAILABLE, message="job runner is closed")
            if self._future is not None and not self._future.done():
                raise SeoError(
                    code=UPSTREAM_UNAVAILABLE,
                    message="one managed crawl is already executing in this server",
                )
            request = prepare_run(self.config, job_id, start, max_urls)
            self._future = self._pool.submit(
                run_crawl_job, self.config, job_id, request, stop=self._stop
            )
            self._future.add_done_callback(self._observe)
            return ok(
                {
                    "job_id": job_id,
                    "request_sha256": request.digest,
                    "accepted": True,
                    "completion_confirmed": False,
                },
                meta={
                    "limitations": [
                        "Accepted for execution, not proof of claim or completion.",
                        "Poll durable job status; no automatic retry.",
                    ]
                },
            )

    @staticmethod
    def _observe(future: Future[dict[str, Any]]) -> None:
        try:
            future.result()
        except Exception:
            # No URL, configuration, token or exception content in logs.
            logger.warning("managed crawl worker ended without a confirmed response")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop.set()
        # An active worker observes stop via its own claim, never another worker's.
        # A blocking fetch cannot be preempted. Do not report stopped before join.
        self._pool.shutdown(wait=True)
