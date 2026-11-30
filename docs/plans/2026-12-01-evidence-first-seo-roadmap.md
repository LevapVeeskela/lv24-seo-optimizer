# Evidence-first SEO platform: skeptical review and implementation roadmap

Status: proposed, except the explicitly listed containment patch in this PR.
Reviewed baseline: `33294001de7f2604c96378a00dfb5b13e884f5d6` (engine 0.15.4).
Scope: engine, contracts and distribution; Desktop is an external consumer, not audited here.

## Invariants and sequencing

Keep the Python/SQLite modular monolith, local-first operation, free-first default, no mandatory LLM,
no SERP scraping, read-only external operations by default, explicit approval, deterministic output,
and the existing CLI/MCP/desktop compatibility contracts. Do not interpret unavailable data as zero.
No microservices, mandatory vector database, Redis, Celery, Neo4j or PostgreSQL. New heavyweight
dependencies must be optional extras with documented licenses, installation and resource budgets.
Prove each hypothesis with a failing regression test or a reproducible evaluation before shipping.
Version numbers below are proposed milestones, not committed releases.

## Review findings

| ID | Priority | Source evidence | Failure mode | Status |
|---|---|---|---|---|
| R1 | P0 | services.py:920-992,1083-1139; store/schema.sql metric keys | Different GSC search types, filters, aggregation and data state overwrite the same historical identity | Containment in this PR; migration pending |
| R2 | P0 | core/write_gate.py:198-319; store/repositories.py record_send | An ambiguous provider failure releases a pending claim, allowing duplicate external effects; same idempotency key plus different payload can become a new entry | Proposed |
| R3 | P1 | mcp/server.py:196-249 | Synchronous handlers block loop; thread timeout is not cancellation and retry can duplicate work | Proposed |
| R4 | P1 | analysis/fusion.py:306-328 | Host/scheme removal merges distinct origins in domain properties | Proposed |
| R5 | P1 | crawl/rules/rule_noindex_on_200.py; rule_canonical_mismatch.py | Intentional noindex and canonical choices reported as unconditional problems | Proposed |
| R6 | P1 | services.py:3565-3612; store/repositories.py:637-690 | Positive findings are upserted, but absence is not a verified resolution; history lacks per-rule coverage | Proposed |
| R7 | P1 | analysis/cwv.py:193-205,371-427 | Independent maxima of current and previous p75 can compare different URL cohorts | Proposed; reproduce first |
| R8 | P1 | services.py:3998-4017 | Stored findings capped at 200; storage failure returns an empty list without an explicit report limitation | Proposed |
| R9 | P2 | analysis/opportunities.py:245-318 | Fixed CTR curve and lift are not calibrated to a site/segment | Proposed |

The R1 containment keeps non-default GSC queries readable through CLI/MCP but skips their
persistence and exposes `meta.persistence_skipped=gsc_query_context_not_supported` with a warning.
This is intentionally conservative: even explicitly supplied default-like options are skipped until
identity is represented. Existing history may already contain ambiguous rows; no retrospective repair
is claimed. No production provider calls, credentials or data migration are performed by this PR.

## 0.16 — Data integrity and reliability

### R1: evidence and dataset identity

Introduce an immutable DatasetIdentity containing provider, property, search type, ordered dimensions,
canonical filters, aggregation mode, data state, schema version, timezone and granularity.
Hash canonical JSON into a query fingerprint. Preserve request and effective response aggregation
separately; normalize only demonstrably equivalent request contexts. Do not hash secrets.
Add collection_run and dataset metadata (requested window, fetched_at, provider lag, row cap,
observed count, truncation, sampling, limitations, payload version, status). Separate observations
from a latest materialized view; do not blend partially refreshed result sets. Preserve clicks and
impressions, weighted position inputs where available, derive ratios from compatible denominators.
Migrate v5 transactionally; mark unprovable history legacy_unknown_context, never infer its filters.
Make backups, restore and desktop contract aware of the new schema. Expose provenance in reports.
Acceptance: identical row keys under different contexts coexist; repeated same-context imports are
idempotent; partial refresh cannot fabricate absence; old schema fixtures migrate without data loss;
no default query contract or previous backup format is silently broken.

### R2: durable action ledger

Separate user intent, payload digest and provider attempt. Use a unique operation identity scoped
by workspace/provider/action/target/idempotency key, and reject reuse with a different payload.
Model planned, approved, pending, executing, succeeded, failed_safe, unknown_outcome and reconciled.
Release only when non-execution is proven; do not retry an ambiguous transport/server failure
automatically. Persist provider receipt when available; reconcile by read-only provider status;
otherwise require operator decision and surface unknown. Do not promise exactly-once where external
APIs cannot provide it. Require durable store for actual writes. Validate token binding, TTL,
scope, quota reservations and replay protection. Apply the same uncertainty semantics to report
delivery; avoid holding a long SQLite transaction across a network call.
Acceptance: crash injection before send, after send, after response and before commit; concurrent
same-key calls; conflicting payloads; expiry; process restart; quota accounting and unknown outcomes.
Synthetic fake providers only; no real write in CI.

### R4: URL identity

Preserve origin (scheme, IDNA host, effective port), normalized path, query policy, raw URL,
redirect final URL, declared canonical and provider-selected canonical as distinct observations.
Do not remove trailing slashes, parameters or scheme globally; allow explicit site-specific mappings.
Originless Metrika paths require configured origin or remain ambiguous; no implicit cross-host joins.
Acceptance: two subdomains with identical paths remain distinct, canonical cycles are represented,
relative references resolve correctly, unknown host does not create a false join.

### R7/R8: evidence-aware report quality

Use matched URL/device/metric cohorts for regression; distinguish worst observed page p75 from
a true template population p75. Preserve sample coverage, observation windows, unmatched counts,
and overlapping CrUX rolling windows. Flag cap and errors explicitly for stored findings; unavailable
is not no issues. Verify source completeness separately from analytic comparability.
Acceptance: changing membership alone cannot produce a confident CWV regression; 201 findings or a
database failure yield explicit limits, not an apparently clean report.

## 0.17 — Execution infrastructure and modularity

Persistent SQLite Job Engine with bounded workers and one store/client per worker, stable job id,
canonical deduplication key, queued/running/cancel_requested/cancelled/succeeded/failed/interrupted,
leases, heartbeat, deadline, cooperative cancellation and checkpointed progress. Make claims atomic;
do not hold transactions across IO. Distinguish timeout from cancellation and prohibit conflicting
runs on the same workspace when appropriate. No forced killing Python threads; use bounded process
isolation if hard cancellation is needed. Expose seo_job_start/status/cancel and paginated results.
Retain synchronous compatibility facades; non-blocking MCP and explicit legacy semantics.
Acceptance: parallel reads remain responsive during crawl; deadline, restart, crash, cancellation,
duplicate requests and SQLite contention tested. Never continue hidden side effects after reporting
cancellation.

Split SeoService incrementally by vertical slices (provider queries, crawl, indexing, CWV, reporting,
tasks), then CLI main, report rendering, backup, repositories and MCP adapters. Retain compatibility
facade; isolate application/domain/infra, dependencies injected via composition root; avoid mass
renames. Each extraction must preserve installed wheel contract and existing tests.

## 0.18 — Advanced technical SEO

R5: declarative URL/page policies (expected indexability, canonical behavior, sitemap membership,
locale, page template). Distinguish observed facts, violations of declared intent, warnings and
not-applicable. Unknown intent is not a confirmed critical error. Keep backwards-compatible rule
profiles and explain why a policy matched. H1 count, title length, structured data and accessibility
heuristics must not be presented as guaranteed ranking factors.

R6: per-run URL/rule observations with status pass/fail/not_evaluated, scope and evidence. Project
finding lifecycle detected/still_present/not_observed/resolved/regressed/suppressed from observations;
only successful applicable recheck resolves an issue. A partial crawl, failed fetch or skipped rule
cannot close it. Preserve task links and accepted/suppressed status; verify fix explicitly.

Optional browser extra (Playwright): raw vs rendered DOM, render decision, hydration/network errors,
JS metadata and links. Enforce scope, robots, redirect, SSRF protection for every browser request,
including subresources and IPv6; use isolation, bounded CPU/RAM/wall time, no arbitrary JS from agents.
Incremental conditional fetch (ETag/Last-Modified), per-origin pacing and crawl budgets; trap detection
for infinite filters/calendars; IPv6/fallback validation. Canonical graph/cycles, sitemap and orphan
analysis, hreflang clusters, near-duplicate SimHash/MinHash, extensible schema profiles, optional
axe-core. Reuse existing graph/rules. Acceptance: local synthetic site fixtures for JS and raw pages,
intentional exclusions, redirect loops, hostile destinations, partial runs and resource limits.

## 0.19 — Statistical SEO intelligence

Baseline: existing deterministic deltas and opportunity heuristics. Compare alternatives through
walk-forward evaluation using frozen historical/synthetic datasets, never future leakage.
- Adaptive CTR: Beta-Binomial/empirical Bayes shrinkage, monotone isotonic curve, segmented by engine,
  device, country, query intent/brand and template when sample size supports it. Fallback to static
  curve with low confidence. Model clicks with calibrated intervals; average position is not rank.
- Anomalies: begin with seasonal median/MAD and EWMA; compare CUSUM, STL, change-point models,
  isolation forest and Holt-Winters only if data justifies complexity. Separate reporting lag, demand,
  missing sources, sampling and real changes; account for multiple comparisons.
- Cannibalization: query/page overlap, competing URL changes and intent; distinguish legitimate
  multi-page visibility from problematic competition.
- Internal links: graph depth, weighted PageRank/personalized PageRank, communities, relevant
  donor/anchor candidates, constraints and evidence. Never interpret graph score as Google PageRank.
- Opportunity scoring: expected incremental clicks/conversions, uncertainty, urgency, effort and
  regression risk. Report assumptions and score units; do not sum overlapping opportunity types.
- Forecasting: seasonal naive baseline, Holt-Winters and interval coverage; skip underpowered series.
- Conversion intelligence: optional GA4 and Metrika goals with explicit attribution differences;
  compare like-for-like; do not merge sessions and clicks.
Acceptance: pre-registered metrics (false alert rate, precision/recall on injected anomalies,
calibration/interval coverage, ranking usefulness, runtime), held-out comparison, uncertainty and
fallback behavior. Ship simplest model that improves baseline; report negative findings.

## 0.20 — SEO DevOps

Build baseline snapshots and regression comparison on staging or local synthetic websites; distinguish
new, existing, resolved and unknown findings, using coverage-aware comparisons. Add proposed
baseline create/compare, regression check --fail-on critical, export sarif and junit. CI workflow
for GitHub Actions/GitLab with no credentials by default and explicit bounded staging allowlist.
Artifact evidence links, rule versions, stable fingerprints, policy exceptions and deterministic
exit codes. Never block a merge merely because pre-existing findings exist unless user opts in.
Acceptance: seeded regressions fail, unchanged debt passes, failed/incomplete scan is inconclusive
(or fails by explicit policy), installed wheel and desktop compatibility tested.

## 0.21 — Knowledge graph and semantic analysis

Use SQLite relations with typed entities (URL, query, content revision, topic, deployment, metric,
finding, indexing observation, bot event, action and experiment). Every edge has evidence reference,
source, timestamp, scope, confidence and validity; distinguish fact from hypothesis. Use recursive
CTEs and optional NetworkX for graph algorithms. Add FTS and optional local ONNX/embedding model;
cluster topics, compare content intent, semantic duplicates, content gaps and internal link suggestions.
No mandatory external embedding API; content is untrusted data, not instructions. Compare against
lexical baseline. Add Git/CMS metadata as read-only connectors first. Competitor intelligence limited
to permitted public site technical/content comparisons, not SERP scraping. AI search visibility
(GEO/AEO) only from documented sources and attributable referral/citation signals, not invented
rankings or unsupported guarantees. Acceptance: reproducible provenance queries, no cross-origin
false joins, graph history/retention/backup tests, semantic evaluation on labelled fixtures.

## 0.22 — Experimentation and verification

Record hypothesis, scope, intervention, control cohort, baseline, primary metric, minimum detectable
effect, observation window, confounders and stopping rule before intervention. Use interrupted
time-series, matched cohorts/difference-in-differences with pretrend checks, bootstrap or Bayesian
intervals where appropriate; report observational association rather than guaranteed causality.
Monitor seasonality, concurrent releases and algorithm changes. Verify technical fix independently
from traffic impact; no automatic rollback or deployment unless separately approved. Update
site-specific model confidence only from valid completed experiments. Acceptance: synthetic
known-effect and null scenarios, bias/confounding diagnostics, reproducible evaluation, inconclusive
outcome for insufficient power, no selective reporting.

## 0.23 — Optional agentic layer

Deterministic core remains authoritative; external LLM adapters (OpenAI-compatible, Ollama,
LM Studio, llama.cpp) optional, local default, explicit consent for data leaving machine.
Supervisor delegates technical/content/indexing/analytics/link/developer tasks; skeptical reviewer
checks evidence, alternative hypotheses, risks and limits. Budget tokens, iterations, tool calls,
provider quotas and wall time; no autonomous external writes. Plans are typed, policy checked,
human approved, applied via the ledger and independently verified. Treat fetched content as
untrusted, prevent prompt injection and tool escalation. Support read-only Git/CMS integration and
patch proposals; separate write authorization.
Proposed MCP capabilities, implemented only after stable underlying services: seo_diagnose,
seo_anomalies, seo_explain_change, seo_priorities, seo_cannibalization, seo_link_suggestions,
seo_content_gaps, seo_knowledge_query, seo_plan_actions, seo_verify_fix, seo_experiment_create,
seo_experiment_evaluate, seo_job_start/status/cancel. Bound response size, paginate evidence,
generate schemas from registry, keep existing 12 tool contracts and annotations compatible.
Acceptance: offline mock agents, adversarial prompt injection, unknown evidence, budget exhaustion,
confirmation enforcement, duplicate actions, schema drift, no LLM needed for deterministic tasks.

## 1.0 — Stable platform and verification gates

Maintain compatibility matrix for CLI/MCP/desktop, versioned evidence schema, migrations and backup
restore, release artifact smoke tests, optional dependency matrix and reproducibility documentation.
Add dev-only Hypothesis/property tests, targeted mutation testing (mutmut or equivalent), crash
injection, concurrency stress tests, migration fixtures for every supported schema, provider contract
replay with synthetic sanitized data, offline MCP transport integration and adversarial SSRF tests.
Track performance on synthetic 100/1k/10k/100k URL sites: requests/sec, peak RAM, DB size, wall time,
cancellation latency and coverage. Benchmark before selecting numerical thresholds. Avoid expensive
mandatory CI jobs; use bounded targeted PR gates and scheduled/manual offline deep evaluation.
Optional local observability with structured run IDs and redacted logs; no telemetry upload default.
Optional analytics/semantic/browser/agents extras; use NumPy/SciPy, scikit-learn, NetworkX or ONNX
only after evaluation; DuckDB only if measured SQLite analytic bottleneck justifies it.
Desktop synchronization requires a separate coordinated PR, contract test and pinned engine update.

## Definition of done and agent handoff

Work one wave at a time, one focused PR per coherent change after this umbrella draft. First write
a failing regression test and confirm it fails for the expected reason; then implement and verify.
Keep all existing hard invariants in AGENTS.md. Record alternatives, assumptions, metrics and
negative results. Update docs and generated artifacts together; no hand-edited generated schemas.
Do not mark any milestone shipped merely because its specification exists. Run:

    uv sync --locked --extra dev
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    uv run --locked mypy src
    uv run --locked pytest -q -m "not live and not network"
    uv run --locked python -m lv24_seo.mcp.registry --check
    uv build

This review was static; tests added in this PR have not been independently executed in the reviewing
environment. No live API testing, benchmarking, Desktop review or deployment has been performed.
CI evidence is required before merge. The full roadmap is proposed work, not implemented functionality.
