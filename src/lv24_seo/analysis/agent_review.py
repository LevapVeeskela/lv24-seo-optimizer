"""Two independently prompted selectors, followed by deterministic catalogue validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lv24_seo.analysis.action_plan import build_action_plan
from lv24_seo.analysis.clusters import _invalid
from lv24_seo.analysis.local_review import (
    MAX_COMPLETION_TOKENS,
    MAX_PROMPT_TOKENS,
    ReviewAdapter,
    _select,
)


def review_agents(
    db: Path,
    previous_id: int,
    current_id: int,
    url: str,
    *,
    planner: ReviewAdapter,
    reviewer: ReviewAdapter | None = None,
    allow_cloud: bool = False,
    depth: int = 1,
    page_limit: int = 30,
    max_actions: int = 10,
    strict: bool = False,
) -> dict[str, Any]:
    adapters = [planner] if reviewer is None else [planner, reviewer]
    for adapter in adapters:
        adapter.validate(allow_cloud=allow_cloud)
    if reviewer is not None and (planner.provider, planner.model) == (
        reviewer.provider,
        reviewer.model,
    ):
        raise _invalid("planner and reviewer must use distinct provider/model identities")
    if allow_cloud and all(a.provider == "local" for a in adapters):
        raise _invalid("cloud consent requires an explicit cloud provider")

    def fresh(proposal: bytes | None = None) -> dict[str, Any]:
        return build_action_plan(
            db,
            previous_id,
            current_id,
            url,
            proposal=proposal,
            depth=depth,
            page_limit=page_limit,
            max_actions=max_actions,
            strict=strict,
        )

    initial = fresh()
    data = initial["data"]
    candidates = data["candidates"]
    if not candidates or (strict and initial["meta"]["truncated"]):
        data["agent_review"] = {
            "profile": "bounded_review_consensus_v1",
            "status": "skipped_no_candidates" if not candidates else "skipped_strict_incomplete",
            "agents": [],
            "cloud_model_calls": 0,
            "consensus_is_not_authorization": True,
        }
        return initial

    # Preflight all credentials before the first potentially billable call.
    for adapter in adapters:
        adapter.connection(allow_cloud=allow_cloud)

    def proposal(indices: list[int]) -> bytes:
        return json.dumps(
            {
                "version": 1,
                "graph_sha256": data["graph_sha256"],
                "catalogue_sha256": data["catalogue_sha256"],
                "action_ids": [candidates[i - 1]["id"] for i in indices],
            }
        ).encode()

    selections: list[set[int]] = []
    agents: list[dict[str, Any]] = []
    for adapter in adapters:
        indices, usage = _select(
            adapter.model,
            adapter.port,
            candidates,
            provider=adapter.provider,
            allow_cloud=allow_cloud,
        )
        # Re-read evidence after each call, including before the second call.
        # A stale catalogue is a failure, never a partial model fallback.
        fresh(proposal(indices))
        selections.append(set(indices))
        agents.append(
            {
                "provider": adapter.provider,
                "model": adapter.model,
                "role": "planner" if len(agents) == 0 else "reviewer",
                "selected_action_ids": [candidates[i - 1]["id"] for i in indices],
                "usage": usage,
            }
        )
    common = set.intersection(*selections)
    disagreement = set.union(*selections) - common
    checked = fresh(proposal(sorted(common))) if common else fresh()
    if (
        checked["data"]["graph_sha256"] != data["graph_sha256"]
        or checked["data"]["catalogue_sha256"] != data["catalogue_sha256"]
    ):
        raise _invalid("stale agent catalogue after review")
    checked["data"]["budget"]["model_calls"] = len(agents)
    checked["meta"]["request_count"] = len(agents)
    if disagreement:
        checked["meta"]["truncated"] = True
    checked["data"]["agent_review"] = {
        "profile": "bounded_review_consensus_v1",
        "status": (
            "no_consensus" if not common else "partial_consensus" if disagreement else "validated"
        ),
        "agents": agents,
        "cloud_model_calls": sum(a.provider != "local" for a in adapters),
        "disputed_action_ids": [candidates[i - 1]["id"] for i in sorted(disagreement)],
        "total_usage": {
            k: sum(a["usage"][k] for a in agents)
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        },
        "max_reported_prompt_tokens": MAX_PROMPT_TOKENS * len(adapters),
        "max_requested_completion_tokens": MAX_COMPLETION_TOKENS * len(adapters),
        "consensus_is_not_authorization": True,
    }
    checked["meta"]["limitations"].extend(
        [
            "Each model sees only the same numbered action kinds, not the other model's response.",
            "Only unanimous selections are retained; disagreement marks incomplete coverage.",
            "Distinct model identities do not establish independence or factual correctness.",
            "Cloud consent can incur costs; reported usage is not a hard quota.",
            "No retries, fallback, external tool calls, execution, or writes.",
        ]
    )
    return checked
