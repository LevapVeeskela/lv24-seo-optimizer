"""Two independently prompted selectors, followed by deterministic catalogue validation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from lv24_seo.analysis.action_plan import PRIORITY, build_action_plan
from lv24_seo.analysis.clusters import _invalid
from lv24_seo.analysis.local_review import (
    MAX_COMPLETION_TOKENS,
    MAX_PROMPT_TOKENS,
    ReviewAdapter,
    ReviewAttempts,
    _select,
)
from lv24_seo.core.errors import SeoError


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
    evidence_context: bool = False,
    require_top_tier: bool = False,
    expected_graph_sha256: str | None = None,
    expected_catalogue_sha256: str | None = None,
) -> dict[str, Any]:
    if require_top_tier and not (strict and evidence_context):
        raise _invalid("top-tier coverage requires strict typed evidence context")
    if (expected_graph_sha256 is None) != (expected_catalogue_sha256 is None) or any(
        not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
        for value in (expected_graph_sha256, expected_catalogue_sha256)
        if value is not None
    ):
        raise _invalid("require both exact expected review snapshot SHA-256 values")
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
            include_context=evidence_context,
        )

    initial = fresh()
    data = initial["data"]
    if expected_graph_sha256 is not None and (
        data["graph_sha256"] != expected_graph_sha256
        or data["catalogue_sha256"] != expected_catalogue_sha256
    ):
        raise _invalid("stale expected review snapshot; refresh before model calls")
    candidates = data["candidates"]
    context = data["review_context"] if evidence_context else None
    profile = "typed_evidence_consensus_v1" if evidence_context else "bounded_review_consensus_v1"
    if require_top_tier:
        profile = "typed_evidence_consensus_top_tier_v1"
    if not candidates or (strict and initial["meta"]["truncated"]):
        data["agent_review"] = {
            "profile": profile,
            "status": "skipped_no_candidates" if not candidates else "skipped_strict_incomplete",
            "agents": [],
            "cloud_model_calls": 0,
            "consensus_is_not_authorization": True,
            **(
                {
                    "priority_coverage": {
                        "status": "unavailable",
                        "required_action_ids": None,
                        "missing_action_ids": None,
                    }
                }
                if require_top_tier
                else {}
            ),
        }
        return initial

    attempts = ReviewAttempts()
    try:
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
                context=context,
                role="planner" if not agents else "reviewer",
                attempts=attempts,
            )
            # Re-read evidence after each call, including before the second call.
            # A stale catalogue is a failure, never a partial model fallback.
            observed = fresh(proposal(indices)) if indices else fresh()
            if (
                observed["data"]["graph_sha256"] != data["graph_sha256"]
                or observed["data"]["catalogue_sha256"] != data["catalogue_sha256"]
                or observed["data"].get("review_context_sha256")
                != data.get("review_context_sha256")
            ):
                raise _invalid("stale agent catalogue after review")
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
        priority_gap = []
        if evidence_context and common:
            lowest = max(PRIORITY[candidates[i - 1]["kind"]] for i in common)
            priority_gap = [
                c["id"]
                for i, c in enumerate(candidates, start=1)
                if i not in common and PRIORITY[c["kind"]] < lowest
            ]
        coverage = None
        if require_top_tier:
            top = min(PRIORITY[c["kind"]] for c in candidates)
            required = [c["id"] for c in candidates if PRIORITY[c["kind"]] == top]
            missing = [
                c["id"]
                for i, c in enumerate(candidates, 1)
                if PRIORITY[c["kind"]] == top and i not in common
            ]
            coverage = {
                "status": "missing" if missing else "complete",
                "required_action_ids": required,
                "missing_action_ids": missing,
            }
            if common:
                gaps = set(priority_gap) | set(missing)
                priority_gap = [c["id"] for c in candidates if c["id"] in gaps]
        checked = fresh(proposal(sorted(common))) if common else fresh()
        if (
            checked["data"]["graph_sha256"] != data["graph_sha256"]
            or checked["data"]["catalogue_sha256"] != data["catalogue_sha256"]
            or checked["data"].get("review_context_sha256") != data.get("review_context_sha256")
        ):
            raise _invalid("stale agent catalogue after review")
        checked["data"]["budget"]["model_calls"] = len(agents)
        checked["meta"]["request_count"] = len(agents)
        if disagreement or not common or priority_gap:
            checked["meta"]["truncated"] = True
        checked["data"]["agent_review"] = {
            "profile": profile,
            "status": (
                "no_consensus"
                if not common
                else "priority_gap"
                if priority_gap
                else "partial_consensus"
                if disagreement
                else "validated"
            ),
            "agents": agents,
            "cloud_model_calls": sum(a.provider != "local" for a in adapters),
            "disputed_action_ids": [candidates[i - 1]["id"] for i in sorted(disagreement)],
            **(
                {
                    "priority_gap_action_ids": priority_gap,
                    "priority_check": "gap"
                    if priority_gap
                    else "passed"
                    if common
                    else "abstained",
                }
                if evidence_context
                else {}
            ),
            **({"priority_coverage": coverage} if require_top_tier else {}),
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
                (
                    "Typed context and distinct role prompts; "
                    "empty selection is explicit abstention."
                    if evidence_context
                    else "Each model sees only numbered action kinds, not the other model response."
                ),
                "No model sees the other model's response.",
                *(
                    ["Selecting a lower priority while omitting higher priority marks incomplete."]
                    if evidence_context
                    else []
                ),
                *(
                    ["Every candidate in the highest priority tier must be selected unanimously."]
                    if require_top_tier
                    else []
                ),
                "Only unanimous selections are retained; disagreement marks incomplete coverage.",
                "Distinct model identities do not establish independence or factual correctness.",
                "Cloud consent can incur costs; reported usage is not a hard quota.",
                "No retries, fallback, external tool calls, execution, or writes.",
            ]
        )
        return checked
    except SeoError as exc:
        exc.detail = {**exc.detail, "review_attempts": attempts.failure_detail()}
        raise
