"""Versioned, additive feature declarations for clients of the CLI.

Names describe implemented interfaces, not runtime availability, credentials,
model quality, user consent or permission to write.
"""

from typing import Any

# Values document the concrete CLI command/option backing each feature.
FEATURES: dict[str, tuple[str, ...]] = {
    "job.progress.v1": ("job", "status", "--json"),
    "job.recovery_guard.v1": ("job", "recover-failed", "--confirm-local-interrupted"),
    "job.recovery_inspection.v1": ("job", "recover-inspect", "--json"),
    "job.durable_run_link.v1": ("job", "status", "--json"),
    "job.foreground_crawl.v1": ("job", "run", "--allow-network"),
    "crawl.isolated_snapshot_replay.v1": ("crawl", "--render-runtime", "--render-allow-network"),
    "crawl.adaptive_batches.v1": ("crawl", "--adaptive-workers"),
    "crawl.parallel_batches.v1": ("crawl", "--workers"),
    "report.action_plan.v1": ("report", "action-plan"),
    "report.agent_cloud_adapters.v1": ("report", "agent-review", "--allow-cloud-review"),
    "report.agent_mistral.v1": ("report", "agent-review", "--planner-provider"),
    "report.agent_snapshot_bound.v1": ("report", "agent-review", "--expected-graph-sha256"),
    "report.agent_consensus.v1": ("report", "agent-review"),
    "report.agent_typed_context.v1": ("report", "agent-review", "--evidence-context"),
    "report.agent_top_tier.v1": ("report", "agent-review", "--require-top-tier"),
    "report.ctr_pooled_history.v1": ("report", "ctr-evaluation", "--history-windows"),
    "report.evidence_graph.v1": ("report", "evidence-graph"),
    "report.experiment_archive.v1": ("report", "experiment-register"),
    "report.experiment_decision.v1": ("report", "experiment-decide"),
    "report.experiment_status.v1": ("report", "experiment-status"),
    "report.experiment_power.v1": ("report", "experiment-power"),
    "report.experiment_result_binding.v1": ("report", "seo-experiment", "--expected-result-sha256"),
    "report.knowledge_index.v1": ("report", "knowledge-index"),
    "report.knowledge_search.v1": ("report", "knowledge-search"),
    "report.knowledge_vectors.v1": ("report", "knowledge-vectors"),
    "report.knowledge_vector_scale.v1": ("report", "knowledge-vectors", "--max-nodes"),
    "report.multi_graph_ann_artifact.v1": ("report", "knowledge-ann-build"),
    "report.multi_graph_ann.v1": ("report", "knowledge-multi-search", "--ann-candidates"),
    "report.multi_graph_cache.v1": ("report", "knowledge-multi-search", "--manifest"),
    "report.multi_graph_lexical.v1": ("report", "knowledge-multi-search"),
    "report.multi_graph_semantic.v1": (
        "report",
        "knowledge-multi-search",
        "--local-embedding-model",
    ),
    "report.render_parity.v1": ("report", "render-parity"),
    "report.isolated_render_replay.v1": ("report", "render-replay", "--allow-network"),
    "report.isolated_offline_replay.v1": ("report", "render-offline-replay", "--manifest-sha256"),
    "report.isolated_crawl_bound_replay.v1": (
        "report",
        "render-offline-replay",
        "--crawl-evidence-sha256",
    ),
    "report.adaptive_anomaly.v1": ("report", "robust-anomalies", "--adaptive"),
    "report.weekly_anomaly.v1": ("report", "robust-anomalies", "--weekly"),
}


def capability_manifest() -> dict[str, Any]:
    return {"schema_version": 1, "features": sorted(FEATURES)}
