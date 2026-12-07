"""Bounded typed provenance graph over an explicit pair of crawl observations."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict, deque
from contextlib import closing
from pathlib import Path
from typing import Any

from lv24_seo.analysis.canonical_graph import _identity
from lv24_seo.analysis.finding_lifecycle import project_lifecycle, read_finding_runs_on_connection
from lv24_seo.analysis.page_policy import RULE_IDS, fingerprint
from lv24_seo.core.envelope import partial
from lv24_seo.core.errors import INVALID_INPUT, UPSTREAM_UNAVAILABLE, SeoError
from lv24_seo.store.finding_resolution import MAX_RECEIPT_BYTES, _receipt, _require_schema

MAX_GRAPH_PAGES = 30
MAX_DEPTH = 3
MAX_TASKS_PER_FINDING = 5
MAX_CANONICAL_EDGES = 500


def _invalid(message: str) -> SeoError:
    return SeoError(code=INVALID_INPUT, message=message)


class _Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}

    def node(self, kind: str, key: Any, **data: Any) -> str:
        identifier = kind + ":" + fingerprint(key)
        candidate = {"id": identifier, "type": kind, **data}
        if identifier in self.nodes and self.nodes[identifier] != candidate:
            raise _invalid("graph node identity conflict")
        self.nodes[identifier] = candidate
        return identifier

    def edge(self, source: str, target: str, kind: str, **data: Any) -> None:
        if source not in self.nodes or target not in self.nodes:
            raise _invalid("graph edge endpoint unavailable")
        candidate = {"source": source, "target": target, "type": kind, **data}
        identifier = fingerprint(candidate)
        self.edges[identifier] = {"id": identifier, **candidate}


def _bounded_fields(row: sqlite3.Row, fields: tuple[str, ...]) -> dict[str, Any]:
    result = {key: row[key] for key in fields}
    if any(
        not isinstance(v, (str, int)) or (isinstance(v, str) and len(v) > 4096)
        for v in result.values()
    ):
        raise _invalid("invalid or oversized graph row field")
    return result


def _page_scope(
    root: str,
    rows: list[dict[str, dict[str, Any]]],
    origin: str,
    depth: int,
    limit: int,
) -> tuple[dict[str, int], bool, list[tuple[int, str, str]]]:
    adjacency: dict[str, set[str]] = defaultdict(set)
    declarations = []
    for i, inventory in enumerate(rows):
        for url, row in inventory.items():
            for target in row["canonical_targets"] or []:
                if _identity(target)[1] != origin:
                    continue
                declarations.append((i, url, target))
                adjacency[url].add(target)
                adjacency[target].add(url)
    selected = {root: 0}
    queue = deque([root])
    capped = False
    while queue:
        page = queue.popleft()
        if selected[page] >= depth:
            continue
        for neighbor in sorted(adjacency[page]):
            if neighbor in selected:
                continue
            if len(selected) >= limit:
                capped = True
                continue
            selected[neighbor] = selected[page] + 1
            queue.append(neighbor)
    return selected, capped, declarations


def _local_relations(
    conn: sqlite3.Connection,
    graph: _Graph,
    finding_node: str,
    *,
    url: str,
    rule: str,
    property_id: str,
    projection: dict[str, Any],
    finding: dict[str, Any] | None,
    run_nodes: list[str],
) -> int:
    issue_row = conn.execute(
        "SELECT id,substr(state,1,4097) AS state,substr(first_seen,1,4097) AS first_seen, "
        "substr(last_seen,1,4097) AS last_seen FROM issues "
        "WHERE property_id=? AND url=? AND rule_id=?",
        (property_id, url, rule),
    ).fetchone()
    issue_node = None
    issue_id = None
    if issue_row is not None:
        issue = _bounded_fields(issue_row, ("id", "state", "first_seen", "last_seen"))
        issue_id = issue["id"]
        issue_node = graph.node(
            "issue",
            issue_id,
            **{
                "issue_id": issue_id,
                "current_state": issue["state"],
                "first_seen": issue["first_seen"],
                "last_seen": issue["last_seen"],
            },
        )
        graph.edge(
            finding_node,
            issue_node,
            "shares_local_issue_identity",
            source_kind="current_local_state",
        )
    count = conn.execute(
        "SELECT count(*) FROM tasks WHERE property_id=? AND url=? AND rule_id=?",
        (property_id, url, rule),
    ).fetchone()[0]
    tasks = conn.execute(
        "SELECT id,substr(kind,1,4097) AS kind,substr(state,1,4097) AS state, "
        "substr(created_at,1,4097) AS created_at, "
        "substr(updated_at,1,4097) AS updated_at FROM tasks "
        "WHERE property_id=? AND url=? AND rule_id=? ORDER BY id LIMIT ?",
        (property_id, url, rule, MAX_TASKS_PER_FINDING),
    )
    task_nodes = {}
    for task_row in tasks:
        task = _bounded_fields(task_row, ("id", "kind", "state", "created_at", "updated_at"))
        node = graph.node(
            "task",
            task["id"],
            task_id=task["id"],
            task_kind=task["kind"],
            current_state=task["state"],
            created_at=task["created_at"],
            updated_at=task["updated_at"],
        )
        task_nodes[task["id"]] = node
        graph.edge(
            finding_node, node, "shares_local_task_identity", source_kind="current_local_state"
        )
    if issue_id is None or issue_node is None:
        return max(0, int(count) - len(task_nodes))
    event = conn.execute(
        "SELECT plan_sha256,issue_id,task_id,previous_run_id,current_run_id,applied_at, "
        "CASE WHEN length(CAST(plan_json AS BLOB)) <= ? THEN plan_json END AS plan_json "
        "FROM finding_resolution_events WHERE issue_id=? "
        "AND previous_run_id=? AND current_run_id=?",
        (
            MAX_RECEIPT_BYTES,
            issue_id,
            projection["previous_run"]["id"],
            projection["current_run"]["id"],
        ),
    ).fetchone()
    if event is not None:
        receipt = _receipt(event)
        plan = receipt["plan"]
        if (
            plan["property_id"] != property_id
            or plan["url"] != url
            or plan["rule_id"] != rule
            or plan["finding"] != finding
            or plan["previous_run"] != projection["previous_run"]
            or plan["current_run"] != projection["current_run"]
            or plan["policy_sha256"] != projection["policy_sha256"]
            or plan["crawl_settings_sha256"] != projection["crawl_settings_sha256"]
        ):
            raise _invalid("resolution receipt does not match selected observations")
        node = graph.node(
            "resolution_receipt",
            receipt["plan_sha256"],
            plan_sha256=receipt["plan_sha256"],
            applied_at=receipt["applied_at"],
        )
        graph.edge(
            node,
            issue_node,
            "recorded_issue_resolution",
            source_kind="historical_local_receipt",
            from_state=plan["issue"]["from"],
            to_state=plan["issue"]["to"],
        )
        if plan["task"] is not None:
            task = plan["task"]
            task_node = task_nodes.get(task["id"])
            if task_node is not None and graph.nodes[task_node]["task_kind"] != task["kind"]:
                raise _invalid("historical task identity differs from current task")
            if task_node is None:
                task_node = graph.node(
                    "historical_task_reference",
                    task["id"],
                    task_id=task["id"],
                    task_kind=task["kind"],
                    current_state=None,
                )
            graph.edge(
                node,
                task_node,
                "recorded_task_verification",
                source_kind="historical_local_receipt",
                from_state=task["from"],
                to_state=task["to"],
            )
        for run_node, role in zip(run_nodes, ("previous", "current"), strict=True):
            graph.edge(
                node,
                run_node,
                "receipt_uses_run",
                role=role,
                source_kind="historical_local_receipt",
            )
    return max(0, int(count) - len(task_nodes))


def _build(
    conn: sqlite3.Connection,
    previous: dict[str, Any],
    current: dict[str, Any],
    root: str,
    depth: int,
    limit: int,
    strict: bool,
) -> dict[str, Any]:
    projection = project_lifecycle(previous, current)
    data = projection["data"]
    origin = data["origin"]
    normalized, host = _identity(root)
    if root != normalized or host != origin:
        raise _invalid("graph root must be an exact URL in the observed origin")
    inventories = [{row["url"]: row for row in r["evidence"]["rows"]} for r in (previous, current)]
    if not any(root in inv for inv in inventories):
        raise _invalid("graph root was not listed in either selected run")
    selected, capped, declarations = _page_scope(root, inventories, origin, depth, limit)
    graph = _Graph()
    run_nodes = []
    for run in (previous, current):
        run_nodes.append(
            graph.node(
                "crawl_run",
                run["id"],
                run_id=run["id"],
                started_at=run["started_at"],
                finished_at=run["finished_at"],
                evidence_sha256=run["evidence"]["sha256"],
                scope_complete=run["evidence"]["scope_complete"],
            )
        )
    pages = {}
    for url, distance in sorted(selected.items()):
        pages[url] = graph.node(
            "page",
            url,
            url=url,
            distance=distance,
            listed_in_runs=[
                r["id"]
                for r, inventory in zip((previous, current), inventories, strict=True)
                if url in inventory
            ],
        )
    projected = {(row["url"], row["rule_id"]): row for row in data["findings"]}
    unknown = outside = omitted_tasks = 0
    for url, page_node in pages.items():
        listed = any(url in inv for inv in inventories)
        if not listed:
            unknown += 2
            continue
        for i, inventory in enumerate(inventories):
            row = inventory.get(url)
            if row is None:
                unknown += 1
                continue
            if row["snapshot_sha256"] is None or row["canonical_state"] == "unknown":
                unknown += 1
            outside += sum(_identity(t)[1] != origin for t in row["canonical_targets"] or [])
            graph.edge(
                run_nodes[i],
                page_node,
                "observed_page_snapshot",
                source_kind="stored_crawl_observation",
                snapshot_sha256=row["snapshot_sha256"],
                canonical_state=row["canonical_state"],
                noindex=row["noindex"],
            )
        for rule in RULE_IDS:
            finding = projected.get((url, rule))
            fnode = graph.node(
                "finding",
                [data["property_id"], url, rule],
                url=url,
                rule_id=rule,
                pairwise_state=finding["state"] if finding else None,
            )
            for i, inventory in enumerate(inventories):
                row = inventory.get(url)
                if row is not None:
                    graph.edge(
                        page_node,
                        fnode,
                        "rule_observation",
                        source_kind="stored_crawl_observation",
                        run_id=(previous, current)[i]["id"],
                        snapshot_sha256=row["snapshot_sha256"],
                        observation=row["observations"][rule],
                    )
            omitted_tasks += _local_relations(
                conn,
                graph,
                fnode,
                url=url,
                rule=rule,
                property_id=data["property_id"],
                projection=data,
                finding=finding,
                run_nodes=run_nodes,
            )
    boundary = 0
    canonical_count = 0
    omitted_canonicals = 0
    for i, url, target in sorted(declarations):
        if url not in pages and target not in pages:
            continue
        if url not in pages or target not in pages:
            boundary += 1
            continue
        if canonical_count >= MAX_CANONICAL_EDGES:
            omitted_canonicals += 1
            continue
        row = inventories[i][url]
        graph.edge(
            pages[url],
            pages[target],
            "canonical_declared",
            source_kind="stored_crawl_observation",
            run_id=(previous, current)[i]["id"],
            snapshot_sha256=row["snapshot_sha256"],
            declaration_state=row["canonical_state"],
        )
        canonical_count += 1
    counts = Counter(node["type"] for node in graph.nodes.values())
    incomplete = bool(
        projection["meta"]["truncated"] or capped or omitted_tasks or omitted_canonicals or unknown
    )
    return partial(
        {
            "profile": "typed_crawl_evidence_graph_v1",
            "property_id": data["property_id"],
            "origin": origin,
            "root": pages[root],
            "depth": depth,
            "page_limit": limit,
            "previous_run": data["previous_run"],
            "current_run": data["current_run"],
            "counts": {
                "nodes": len(graph.nodes),
                "edges": len(graph.edges),
                "node_types": dict(sorted(counts.items())),
                "unobserved_page_run_pairs": unknown,
                "outside_origin_declarations": outside,
                "boundary_declarations": boundary,
                "omitted_tasks": omitted_tasks,
                "omitted_canonical_edges": omitted_canonicals,
                "page_limit_reached": capped,
            },
            "nodes": sorted(graph.nodes.values(), key=lambda n: n["id"]),
            "edges": sorted(graph.edges.values(), key=lambda e: e["id"]),
            "site_wide_complete": False,
        },
        meta={
            "total": len(graph.nodes),
            "truncated": incomplete,
            "request_count": 0,
            "data_age_days": None,
        },
        limitations=[
            "Explicit two-run same-origin canonical neighborhood; no graph-wide completeness.",
            "Canonical declarations are markup, not search-engine canonical selection.",
            "Local issue/task states are current at read time, not historical crawl facts.",
            "Shared local identity is not proof of an executed action; receipts are historical.",
            "Depth boundary is intentional; other origins are counted, never joined.",
            "No raw HTML, issue detail or task payload; URLs may contain query parameters.",
            "No migrations, writes, external requests or model inference.",
        ],
        strict=strict,
    )


def inspect_evidence_graph(
    db: Path,
    previous_id: int,
    current_id: int,
    url: str,
    *,
    depth: int = 1,
    limit: int = MAX_GRAPH_PAGES,
    strict: bool = False,
) -> dict[str, Any]:
    if not db.is_file() or type(depth) is not int or not 0 <= depth <= MAX_DEPTH:
        raise _invalid("invalid graph depth or unavailable workspace DB")
    if type(limit) is not int or not 1 <= limit <= MAX_GRAPH_PAGES:
        raise _invalid("invalid graph page limit")
    try:
        with closing(
            sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            _require_schema(conn)
            previous, current = read_finding_runs_on_connection(conn, previous_id, current_id)
            result = _build(conn, previous, current, url, depth, limit, strict)
            conn.rollback()
            return result
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ) as exc:
        raise SeoError(
            code=UPSTREAM_UNAVAILABLE, message="cannot read valid typed evidence graph"
        ) from exc
