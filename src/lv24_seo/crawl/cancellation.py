"""Single-use cooperative stop token for a synchronous crawl."""

from __future__ import annotations

import time


class CrawlCancellation:
    """A monotonic stop flag, also safe for a Python signal handler.

    Only assignment occurs in cancel(); waits poll in short slices. No thread,
    lock or signal handler is installed by the library.
    """

    def __init__(self) -> None:
        self._requested = False

    @property
    def requested(self) -> bool:
        return self._requested

    def cancel(self) -> None:
        self._requested = True

    def checkpoint(self, phase: str, observed_pages: int, http_requests: int) -> None:
        """Optional managed-job observation hook; ordinary crawl tokens do nothing."""
        return None

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self.requested:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.05))
