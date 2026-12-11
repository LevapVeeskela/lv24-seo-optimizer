"""Read-only identity bridge from persisted raw crawl evidence to offline replay."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lv24_seo.analysis.finding_lifecycle import read_finding_run
from lv24_seo.crawl.render_broker import ReplayBroker, _invalid


@dataclass(frozen=True, slots=True)
class CrawlReplayBinding:
    db: Path
    run_id: int
    evidence_sha256: str

    def verify(self, broker: ReplayBroker) -> dict[str, Any]:
        if not re.fullmatch(r"[a-f0-9]{64}", self.evidence_sha256):
            raise _invalid("expected exact crawl evidence SHA-256")
        run = read_finding_run(self.db, self.run_id)
        evidence = run["evidence"]
        if evidence["sha256"] != self.evidence_sha256:
            raise _invalid("stored crawl evidence digest mismatch")
        rows = [row for row in evidence["rows"] if row["url"] == broker.root]
        root_sha = hashlib.sha256(broker.root_html).hexdigest()
        if len(rows) != 1 or rows[0]["snapshot_sha256"] != root_sha:
            raise _invalid("offline replay root does not match the stored crawl snapshot")
        return {
            "crawl_run_id": self.run_id,
            "evidence_sha256": self.evidence_sha256,
            "root_snapshot_sha256": root_sha,
            "root_matches_stored_observation": True,
            "subresource_provenance_verified": False,
        }
