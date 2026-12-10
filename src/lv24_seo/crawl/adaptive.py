"""Bounded opt-in additive increase / multiplicative decrease for page batches."""

from dataclasses import dataclass

from lv24_seo.crawl.models import FetchResult

PROFILE = "batch_aimd_v1"


@dataclass(slots=True)
class BatchController:
    ceiling: int
    current: int = 1
    healthy: int = 0
    peak_submitted: int = 0
    batches: int = 0
    increases: int = 0
    decreases: int = 0

    def observe(self, results: list[FetchResult]) -> None:
        if not results:
            return
        self.batches += 1
        self.peak_submitted = max(self.peak_submitted, len(results))
        if any(
            r.error or r.status >= 500 or r.status == 429 or r.elapsed_ms >= 1500 for r in results
        ):
            self.healthy = 0
            next_size = max(1, self.current // 2)
            self.decreases += int(next_size < self.current)
            self.current = next_size
        elif len(results) == self.current and all(
            200 <= r.status < 300 and 0 <= r.elapsed_ms < 500 for r in results
        ):
            self.healthy += 1
            if self.healthy >= 2:
                self.healthy = 0
                next_size = min(self.ceiling, self.current + 1)
                self.increases += int(next_size > self.current)
                self.current = next_size
        else:
            self.healthy = 0

    def summary(self) -> dict[str, int | str]:
        return {
            "profile": PROFILE,
            "ceiling": self.ceiling,
            "final_batch_limit": self.current,
            "peak_submitted": self.peak_submitted,
            "batches": self.batches,
            "increases": self.increases,
            "decreases": self.decreases,
        }
