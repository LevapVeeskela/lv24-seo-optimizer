"""Explicit post-crawl isolated diagnostic using the actual retained root bytes."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lv24_seo.crawl.cancellation import CrawlCancellation
from lv24_seo.crawl.models import FetchResult
from lv24_seo.crawl.render_acquire import acquire_replay_with_receipt
from lv24_seo.crawl.render_binding import CrawlReplayBinding
from lv24_seo.crawl.render_broker import MAX_RESOURCES, ReplayBroker, _invalid, _origin
from lv24_seo.crawl.render_supervisor import _inspect_broker, _validated_runtime


@dataclass(frozen=True, slots=True)
class CrawlReplayPlan:
    runtime: Path
    scripts: tuple[str, ...] = ()
    stylesheets: tuple[str, ...] = ()

    def resources(self, root: str) -> tuple[tuple[str, str], ...]:
        origin = _origin(root)
        items = (
            (root, "document"),
            *((u, "script") for u in self.scripts),
            *((u, "stylesheet") for u in self.stylesheets),
        )
        if (
            len(items) > MAX_RESOURCES
            or len({u for u, _ in items}) != len(items)
            or any(_origin(u) != origin for u, _ in items)
        ):
            raise _invalid("invalid explicit crawl replay resource list")
        return items

    def preflight(self, root: str) -> None:
        self.resources(root)
        _validated_runtime(self.runtime)


def inspect_crawl_snapshot(
    root: FetchResult,
    plan: CrawlReplayPlan,
    binding: CrawlReplayBinding,
    *,
    cancellation: CrawlCancellation,
) -> dict[str, Any]:
    runtime = _validated_runtime(plan.runtime)
    items = plan.resources(root.url)
    if cancellation.requested:
        raise _invalid("crawl replay cancelled before acquisition")
    initial = ReplayBroker(root.url, [(root, "document", hashlib.sha256(root.body).hexdigest())])
    receipt = binding.verify(initial)
    broker, count = acquire_replay_with_receipt(
        root.url, items, cancellation=cancellation, root_snapshot=root
    )
    if binding.verify(broker) != receipt:
        raise _invalid("stored crawl evidence changed during resource acquisition")
    report = _inspect_broker(
        broker,
        runtime=runtime,
        cancellation=cancellation,
        resource_count=len(items),
        request_count=count,
        strict=False,
    )
    if binding.verify(broker) != receipt or cancellation.requested:
        raise _invalid("crawl replay evidence changed or cancelled before report")
    report["data"]["profile"] = "isolated_crawl_snapshot_replay_v1"
    report["data"]["crawl_binding"] = {
        **receipt,
        "root_reused_from_crawl": True,
        "subresource_acquisition": "explicit_post_crawl_parent",
    }
    report["meta"]["request_budget"] = len(items)
    report["meta"]["limitations"].append(
        "Root bytes reused from this committed crawl. Separate robots-checked resource "
        "acquisition occurs after crawl; it does not establish contemporaneous provenance. "
        "No rendered findings or automatic decisions."
    )
    return report
