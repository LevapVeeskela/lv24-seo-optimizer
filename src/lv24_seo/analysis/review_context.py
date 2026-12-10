"""Closed-schema review context; never include arbitrary graph strings."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from lv24_seo.analysis.clusters import _invalid
from lv24_seo.analysis.page_policy import OBSERVATIONS, RULE_IDS

_ENUMS = {
    "target_type": {"finding", "page", "issue"},
    "rule": {*RULE_IDS, "unknown"},
    "before": {*OBSERVATIONS, "unknown"},
    "after": {*OBSERVATIONS, "unknown"},
    "issue_state": {"open", "fixed", "accepted", "ignored", "unknown"},
}
_TASK_STATES = ("open", "in_progress", "verified", "dismissed", "unknown")


def _safe(value: Any, allowed: set[str]) -> str:
    return value if isinstance(value, str) and value in allowed else "unknown"


def contexts(graph: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = graph["data"]
    nodes = {n["id"]: n for n in data["nodes"]}
    pages = {n["url"]: n for n in nodes.values() if n["type"] == "page"}
    incoming: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in data["edges"]:
        incoming[edge["target"]].append(edge)
        outgoing[edge["source"]].append(edge)
    rows = []
    for action in candidates:
        target = nodes[action["target_node"]]
        ident = target["id"]
        finding = target if target["type"] == "finding" else {}
        if target["type"] == "issue":
            refs = [
                nodes[e["source"]]
                for e in incoming[ident]
                if e["type"] == "shares_local_issue_identity"
            ]
            if len(refs) == 1:
                finding = refs[0]
        fid = finding.get("id")
        related = outgoing.get(fid, []) if fid is not None else []
        local = [nodes[e["target"]] for e in related if e["type"] == "shares_local_issue_identity"]
        issue = target if target["type"] == "issue" else local[0] if len(local) == 1 else {}
        tasks = [nodes[e["target"]] for e in related if e["type"] == "shares_local_task_identity"]

        def observation(run: str, finding_id: str | None) -> str:
            obs = [
                e["observation"]
                for e in incoming.get(finding_id, [])
                if e["type"] == "rule_observation" and e["run_id"] == data[run]["id"]
            ]
            return _safe(obs[0], _ENUMS["after"]) if len(obs) == 1 else "unknown"

        distance = pages.get(finding.get("url", target.get("url")), {}).get("distance")
        counts = dict.fromkeys(_TASK_STATES, 0)
        for task in tasks:
            counts[_safe(task.get("current_state"), set(_TASK_STATES))] += 1
        rows.append(
            {
                "target_type": target["type"],
                "rule": _safe(finding.get("rule_id"), _ENUMS["rule"]),
                "before": observation("previous_run", fid),
                "after": observation("current_run", fid),
                "issue_state": _safe(issue.get("current_state"), _ENUMS["issue_state"]),
                "distance": distance if type(distance) is int and 0 <= distance <= 3 else None,
                "task_counts": counts,
                "evidence_count": len(action["evidence_edge_ids"]),
                "graph_incomplete": bool(graph["meta"]["truncated"]),
            }
        )
    validate_contexts(rows, len(candidates))
    return rows


def validate_contexts(rows: list[dict[str, Any]], count: int) -> None:
    if len(rows) != count:
        raise _invalid("invalid review context count")
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row)
            != {*_ENUMS, "distance", "task_counts", "evidence_count", "graph_incomplete"}
            or any(
                not isinstance(row[k], str) or row[k] not in allowed
                for k, allowed in _ENUMS.items()
            )
            or (
                row["distance"] is not None
                and (type(row["distance"]) is not int or not 0 <= row["distance"] <= 3)
            )
            or type(row["graph_incomplete"]) is not bool
            or type(row["evidence_count"]) is not int
            or not 0 <= row["evidence_count"] <= 100
            or not isinstance(row["task_counts"], dict)
            or set(row["task_counts"]) != set(_TASK_STATES)
            or any(type(v) is not int or not 0 <= v <= 5 for v in row["task_counts"].values())
            or sum(row["task_counts"].values()) > 5
        ):
            raise _invalid("invalid closed-schema review context")
