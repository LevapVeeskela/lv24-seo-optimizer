"""Bounded deterministic action catalogue and independent proposal validation.

No agent execution, shell commands, provider calls or writes.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from lv24_seo.analysis.clusters import _invalid, _unique_pairs
from lv24_seo.analysis.evidence_graph import inspect_evidence_graph
from lv24_seo.analysis.page_policy import fingerprint
from lv24_seo.core.envelope import partial

MAX_ACTIONS = 20
MAX_PROPOSAL_BYTES = 16_000

PRIORITY = {
    "review_observed_failure": 0,
    "collect_missing_evidence": 1,
    "review_resolution_candidate": 2,
    "review_historical_receipt": 3,
}


def _catalogue(graph: dict[str, Any]) -> list[dict[str, Any]]:
    data = graph["data"]
    nodes = {node["id"]: node for node in data["nodes"]}
    current_id = data["current_run"]["id"]
    edges_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
    edges_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in data["edges"]:
        edges_by_target[edge["target"]].append(edge)
        edges_by_source[edge["source"]].append(edge)
    actions: list[dict[str, Any]] = []

    def add(kind: str, target: dict[str, Any], evidence: list[dict[str, Any]]) -> None:
        body = {
            "kind": kind,
            "target_node": target["id"],
            "evidence_edge_ids": sorted(e["id"] for e in evidence),
            "human_review_required": True,
            "execution_authorized": False,
        }
        actions.append({"id": fingerprint(body), **body})

    for node in data["nodes"]:
        if node["type"] != "finding":
            continue
        observations = [
            e
            for e in edges_by_target[node["id"]]
            if e["type"] == "rule_observation" and e["run_id"] == current_id
        ]
        if len(observations) > 1:
            raise _invalid("ambiguous current finding observation")
        state = observations[0]["observation"] if observations else "not_evaluated"
        local = [
            e for e in edges_by_source[node["id"]] if e["type"] == "shares_local_issue_identity"
        ]
        if state == "fail":
            add("review_observed_failure", node, observations)
        elif state == "not_evaluated":
            add("collect_missing_evidence", node, observations)
        elif state == "pass" and node["pairwise_state"] == "resolved":
            # Never recommend closure on partial graph coverage or protected issue states.
            open_issues = [e for e in local if nodes[e["target"]]["current_state"] == "open"]
            if open_issues and not graph["meta"]["truncated"]:
                prior = [
                    e
                    for e in edges_by_target[node["id"]]
                    if e["type"] == "rule_observation"
                    and e["run_id"] == data["previous_run"]["id"]
                    and e["observation"] == "fail"
                ]
                if prior:
                    add("review_resolution_candidate", node, [*prior, *observations, *open_issues])
        for e in local:
            issue = nodes[e["target"]]
            receipts = [
                edge
                for edge in edges_by_target[issue["id"]]
                if edge["type"] == "recorded_issue_resolution"
            ]
            if receipts and issue["current_state"] != "fixed":
                add("review_historical_receipt", issue, receipts)
    for node in data["nodes"]:
        if node["type"] == "page" and current_id not in node["listed_in_runs"]:
            evidence = [
                e for e in edges_by_target[node["id"]] if e["type"] == "observed_page_snapshot"
            ]
            add("collect_missing_evidence", node, evidence)
    return sorted(actions, key=lambda a: (PRIORITY[a["kind"]], a["target_node"], a["id"]))


def _proposal(
    raw: bytes, graph_sha: str, catalogue_sha: str, allowed: dict[str, dict[str, Any]], budget: int
) -> list[dict[str, Any]]:
    if len(raw) > MAX_PROPOSAL_BYTES:
        raise _invalid("agent proposal exceeds byte limit")
    try:
        p = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if (
            not isinstance(p, dict)
            or set(p) != {"version", "graph_sha256", "catalogue_sha256", "action_ids"}
            or type(p["version"]) is not int
            or p["version"] != 1
        ):
            raise ValueError("proposal schema")
        if p["graph_sha256"] != graph_sha or p["catalogue_sha256"] != catalogue_sha:
            raise _invalid("stale agent proposal: refresh action catalogue")
        ids = p["action_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= budget:
            raise _invalid("agent proposal exceeds action budget or is empty")
        if any(not isinstance(i, str) or i not in allowed for i in ids):
            raise _invalid("agent proposal contains an unknown or out-of-budget action")
        if len(set(ids)) != len(ids):
            raise _invalid("duplicate agent action")
        return [allowed[i] for i in ids]
    except (ValueError, TypeError, RecursionError, AttributeError) as exc:
        raise _invalid("invalid agent proposal schema") from exc


def build_action_plan(
    db: Path,
    previous_id: int,
    current_id: int,
    url: str,
    *,
    depth: int = 1,
    page_limit: int = 30,
    max_actions: int = 10,
    proposal: bytes | None = None,
    strict: bool = False,
    include_context: bool = False,
) -> dict[str, Any]:
    """Rebuild evidence independently; accept only exact current catalogue IDs."""
    if type(max_actions) is not int or not 1 <= max_actions <= MAX_ACTIONS:
        raise _invalid("invalid action budget")
    graph = inspect_evidence_graph(db, previous_id, current_id, url, depth=depth, limit=page_limit)
    graph_sha = fingerprint({"data": graph["data"], "truncated": graph["meta"]["truncated"]})
    all_actions = _catalogue(graph)
    candidates = all_actions[:max_actions]
    catalogue_sha = fingerprint(
        {"graph_sha256": graph_sha, "budget": max_actions, "actions": candidates}
    )
    selected = None
    if proposal is not None:
        selected = _proposal(
            proposal, graph_sha, catalogue_sha, {a["id"]: a for a in candidates}, max_actions
        )
    extra = {}
    if include_context:
        from lv24_seo.analysis.review_context import contexts

        rows = contexts(graph, candidates)
        extra = {"review_context": rows, "review_context_sha256": fingerprint(rows)}
    omitted = len(all_actions) - len(candidates)
    return partial(
        {
            "profile": "bounded_review_action_plan_v1",
            "graph_sha256": graph_sha,
            "catalogue_sha256": catalogue_sha,
            "property_id": graph["data"]["property_id"],
            "previous_run": graph["data"]["previous_run"],
            "current_run": graph["data"]["current_run"],
            "root": graph["data"]["root"],
            "budget": {
                "max_actions": max_actions,
                "model_calls": 0,
                "external_tool_calls": 0,
                "writes": 0,
            },
            "candidate_count": len(all_actions),
            "omitted_actions": omitted,
            "candidates": candidates,
            "selected_actions": selected,
            "proposal_validated": selected is not None,
            "execution_authorized": False,
            "site_wide_complete": False,
            **extra,
        },
        meta={
            "total": len(all_actions),
            "truncated": bool(omitted or graph["meta"]["truncated"]),
            "request_count": 0,
            "data_age_days": None,
        },
        limitations=[
            "Deterministic review-only action catalogue; no autonomous agent or executor.",
            "Proposals select only current bounded action IDs, never free-text commands.",
            "Graph and catalogue hashes bind the current snapshot, not trusted authorization.",
            "Even validated selections authorize no action, external call, issue closure or write.",
            "Historical receipts and current local state remain distinct.",
            "Incomplete evidence and budget omissions remain explicit; not a site-wide plan.",
        ],
        strict=strict,
    )


def read_proposal(path: Path) -> bytes:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_PROPOSAL_BYTES + 1)
    except OSError as exc:
        raise _invalid("cannot read agent proposal") from exc
    if len(raw) > MAX_PROPOSAL_BYTES:
        raise _invalid("agent proposal exceeds byte limit")
    return raw
