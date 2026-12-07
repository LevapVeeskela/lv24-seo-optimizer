# Evidence-first SEO platform: skeptical review and implementation roadmap

Status: proposed, except the R1 containment that ships with this PR.
Reviewed baseline: `33294001de7f2604c96378a00dfb5b13e884f5d6` (engine 0.15.4) plus the PR branch.
Scope: engine, contracts and distribution. Desktop is an external consumer and was checked only
for direct SQLite access (none: it backs the database file up, it does not query metric tables).
Every finding below was re-checked against the source at the reviewed baseline; the containment and
its tests were executed locally (Windows 11, Python 3.13, `uv` locked environment).

## Invariants and sequencing

Keep the Python/SQLite modular monolith, local-first operation, free-first default, no mandatory
LLM, no SERP scraping, read-only external operations by default, explicit approval, deterministic
output, and the existing CLI/MCP/desktop compatibility contracts. Do not interpret unavailable data
as zero. No microservices, mandatory vector database, Redis, Celery, Neo4j or PostgreSQL. New
heavyweight dependencies must be optional extras with documented licenses, installation and
resource budgets. Prove each hypothesis with a failing regression test or a reproducible evaluation
before shipping. Version numbers below are proposed milestones, not committed releases.

Ordering is deliberate: data integrity first, then the execution substrate, then features that read
the data (analytics, knowledge, experiments). Shipping analytics on top of ambiguous rows would
automate a lie.

## Review findings

| ID | Priority | Source evidence | Failure mode | Status |
|---|---|---|---|---|
| R1 | P0 | `services.py` `_gsc_query`/`_persist_gsc`; `store/schema.sql` metric keys | Different GSC request contexts overwrite the same historical identity | **Confirmed defect**; containment in this PR, migration pending |
| R2 | P0 | `core/write_gate.py:198-319`; `store/repositories.py` `record_send` | An ambiguous provider failure releases a pending claim (duplicate external effect); the same idempotency key with a different payload creates a second claim | **Confirmed defect** |
| R3 | P1 | `mcp/server.py:196-249` | Synchronous handlers block the loop by design; the worker-thread timeout is not cancellation and a retry duplicates work | **Confirmed limitation** |
| R4 | P1 | `analysis/fusion.py:306-327` | Letting `_page_key` drop scheme and host merges distinct origins of a domain property | **Confirmed defect** (precondition: several hosts share a path) |
| R5 | P1 | `crawl/rules/rule_noindex_on_200.py`, `rule_canonical_mismatch.py` | Intentional noindex and intentional canonical consolidation are reported as critical/high problems | **Confirmed defect** (rule applicability) |
| R6 | P1 | `services.py` `_persist_crawl`; `store/repositories.py` `upsert_issue` | Positive findings are upserted, absence never resolves them, and per-run rule coverage is not recorded | **Confirmed limitation** |
| R7 | P1 | `analysis/cwv.py:193-205,371-427` | Independent maxima of current and previous p75 compare different URL cohorts | **Confirmed defect** |
| R8 | P1 | `services.py` `_stored_issue_rows` | Stored findings are capped at 200 and a storage failure returns `[]`, so the report looks clean | **Confirmed defect** |
| R9 | P2 | `analysis/opportunities.py:245-316` | Fixed CTR curve and fixed lift are not calibrated, and are applied to every site | **Proposed enhancement**, not a defect: the output is labelled as a modelled upside |
| R10 | P2 | `services.py` `_metric_key` | Dimension order creates a second key for the same dataset (`page,query` vs `query,page`) | **Confirmed limitation**, fold into the R1 migration |
| R11 | P2 | `services.py` `_persist_gsc`; schema `accuracy` column | A capped or partial response is stored as if it were the dataset; only the response meta says otherwise | **Confirmed limitation**, fold into R1 provenance |

## Verified findings

### R1 — GSC request context is not part of the stored identity

* **Source:** `src/lv24_seo/services.py` (`_gsc_query`, `_persist_gsc`, `_scope_for_dimensions`,
  `_metric_key`), `src/lv24_seo/store/schema.sql` (`metric_daily`, `metric_windows`),
  `src/lv24_seo/providers/gsc/client.py` (`search_analytics`).
* **Root cause:** the natural key is `(property_id, source, date|window, scope, key, metric)`.
  `scope` is the first present of `query`/`page`/`device`/`country`/`total`; `key` is the joined row
  values. Search type, filters, filter lists, data state and aggregation are absent from the key,
  while Google defines them as different datasets.
* **Reproduction:** request a default `web` window (`clicks` 10.0/5.0), then the same window with
  `search_type="image"` returning 1.0/2.0 under the same query keys. The stored values become
  1.0/2.0 for both `clicks` and `impressions`. The same holds for the daily path (4.0/6.0 →
  1.0/2.0) and for `filters`, `filter_lists`, `data_state=all|hourly_all` and
  `aggregation=byPage|byProperty`.
* **Expected:** contexts that describe different datasets never share a stored identity.
* **Actual (baseline):** the later request silently overwrites the earlier one; nothing in the row
  records which context produced it.
* **Impact:** silent corruption of the local history of a documented stable schema. No engine
  report reads `metric_daily`/`metric_windows` today (verified: only the repositories and tests
  reference them), so no current report publishes the wrong number — but backups, external SQLite
  readers and every planned analytics feature would inherit the corruption. This is why the
  containment ships now and the migration gates 0.19.
* **Severity:** high (silent, irreversible without provenance, blocks analytics).
* **Interim remediation (this PR):** persist only the default web dataset; skip persistence for any
  other selector, keep the rows readable in the response, expose
  `meta.persistence_skipped=gsc_query_context_not_supported`, and warn with the specific selectors.
* **Full remediation (0.16):** dataset identity + provenance as described in 0.16.
* **Acceptance (0.16):** identical row keys under different contexts coexist; repeated
  same-context imports are idempotent; a partial refresh cannot fabricate absence; old fixtures
  migrate without loss; the default query contract and the backup format still work.

### R2 — the write gate releases a claim it cannot prove was not executed

* **Source:** `core/write_gate.py` (`apply`, `_claim`, `_release`), `store/repositories.py`
  (`record_send`), schema `sends` primary key `(kind, property_id, period, channel, content_hash)`.
* **Root cause:** `apply()` catches `BaseException` from `execute()` and releases the pending claim.
  A timeout, reset or 5xx after the request left the machine is indistinguishable from a failure
  before it, so the retry re-executes. Separately, `_idempotency_key()` uses the caller key as
  `period` while the digest stays in the primary key, so the same idempotency key with a different
  payload is a new claim.
* **Reproduction:** a fake provider that raises after recording the call; rerun with the same plan
  and key; the provider receives the action twice and the ledger reports `applied` once.
* **Expected:** a claim is released only when non-execution is proven; a reused idempotency key
  with a different payload is rejected, not re-executed.
* **Actual:** both cases execute again.
* **Impact:** duplicate sitemap submissions, recrawl requests, IndexNow pings and report sends;
  wasted provider quota and user-visible noise. Not exactly-once: no provider involved offers it.
* **Severity:** high (external side effects, quota).
* **Remediation:** durable ledger with `planned/approved/pending/executing/succeeded/failed_safe/
  unknown_outcome/reconciled`; release only on proven non-execution; reject key reuse with a
  different digest; reconcile by read-only provider status where the provider offers one; require an
  operator decision otherwise; never hold a SQLite transaction across the network call.
* **Acceptance:** crash injection before send, after send, after response, before commit; concurrent
  same-key calls; conflicting payloads; expiry; process restart; quota accounting; unknown
  outcomes. Synthetic providers only.

### R3 — MCP execution: blocking is intentional, cancellation is not real

* **Source:** `mcp/server.py` (`_owner_loop_tool`, `_offload_tool`).
* **Root cause:** the SQLite connection is bound to the loop thread, so synchronous tools must run
  there; long tools move to a worker with `asyncio.wait_for(asyncio.to_thread(...))`.
* **Expected:** a timed-out tool reports and stops; a retry cannot run twice concurrently.
* **Actual:** the timeout only abandons the wait; the thread keeps running and a retry starts a
  second crawl. Repeated calls can multiply load and write concurrent SQLite transactions.
* **Impact:** a slow client can stack crawls; "cancelled" work still mutates the workspace.
* **Severity:** medium.
* **Remediation:** persistent job records with leases, cooperative checkpoints and
  `cancel_requested`; report timeout as timeout, not cancellation; deduplicate by canonical job key;
  keep the synchronous facade for compatibility. Bounded process isolation only if measurement
  proves threads insufficient.
* **Acceptance:** parallel reads stay responsive during a crawl; deadline, restart, crash,
  cancellation, duplicate request and SQLite contention are covered; no hidden side effects after a
  reported cancellation.

### R4 — page identity drops scheme and host

* **Source:** `analysis/fusion.py` `_page_key`.
* **Root cause:** GSC returns absolute URLs, Metrika returns originless paths; the join key is
  "path plus query", so `https://www.example.com/a`, `http://example.com/a` and
  `https://shop.example.com/a` collapse into `/a` for a domain property.
* **Expected:** different origins stay distinct unless a site explicitly maps them.
* **Actual:** their clicks/impressions/visits are summed into one `page_totals` row and one
  fusion label.
* **Impact:** wrong per-page totals and mis-attributed opportunities on domain properties with
  subdomains or both schemes. Single-origin sites are unaffected (the collapse is what makes the
  Metrika join possible at all).
* **Severity:** medium.
* **Remediation:** resolve a configured origin for provider paths; keep scheme/host in the identity
  and allow explicit site mappings; represent "unknown origin" as ambiguous instead of joining.
* **Acceptance:** two subdomains with identical paths remain distinct; unknown host does not create
  a false join; relative references resolve; canonical/redirect identity is preserved separately.

### R5 — unconditional noindex and canonical findings

* **Source:** `crawl/rules/rule_noindex_on_200.py`, `crawl/rules/rule_canonical_mismatch.py`.
* **Root cause:** the rules only observe a 200 + `noindex`, or a canonical that differs from the
  fetched URL. There is no declared intent, no page-policy input and no severity downgrade.
* **Expected:** intentional noindex (thin pages, filters, legal pages) and intentional canonical
  consolidation are reported as intent deviations or not at all when declared.
* **Actual:** every such page is `critical` / `high`.
* **Impact:** alert fatigue; agents act on deliberate choices. Severity claims are not ranking
  factors.
* **Severity:** medium.
* **Remediation:** URL/page policies with `expected_indexability` and `canonical_behavior`;
  distinguish observed fact, policy violation, warning and not-applicable; keep the current profile
  as the default so existing output is unchanged.
* **Acceptance:** declared exclusions produce no critical finding; undeclared ones still do; the
  finding explains which policy matched.

### R6 — findings never resolve by absence and carry no coverage

* **Source:** `services.py` `_persist_crawl`, `store/repositories.py` `upsert_issue`,
  schema `issues` `UNIQUE (rule_id, property_id, url)` with `state` untouched by a run.
* **Root cause:** only observed violations are written. A crawl run does not record which URLs were
  fetched or which rules applied, so "not reported" cannot be distinguished from "not checked".
* **Impact:** fixed issues stay open forever; a partial or failed crawl cannot be told apart from a
  clean site; the task lifecycle (`tasks`) inherits the same ambiguity.
* **Severity:** medium.
* **Remediation:** per-run URL/rule observations with `pass/fail/not_evaluated` plus scope and
  evidence; project a lifecycle `detected/still_present/not_observed/resolved/regressed/suppressed`;
  only a successful, applicable recheck resolves; preserve accepted/suppressed state.
* **Acceptance:** a partial crawl cannot close a finding; a successful recheck does; a re-run does
  not duplicate the task; the report shows coverage next to the finding count.

### R7 — CWV regression compares unmatched cohorts

* **Source:** `analysis/cwv.py` `_MetricRows.add`, `_build_template`.
* **Root cause:** `current` is the maximum p75 over the current rows of a template/device group and
  `previous` the maximum over rows that carry a previous value. The two maxima can come from
  different URLs, and a URL present only in the current sample contributes to the numerator.
* **Impact:** a confident regression can be produced by membership change alone; a template with
  one new slow URL is flagged even when every compared URL improved.
* **Severity:** medium-high (false positives drive wrong work).
* **Remediation:** compare matched URL/device/metric pairs; require a minimum matched sample;
  report unmatched counts and rolling-window overlap; distinguish worst observed page p75 from a
  template population p75.
* **Acceptance:** changing membership alone cannot create a regression; matched pairs with a real
  regression still do; unmatched and compared counts appear in the output.

### R8 — stored findings are capped and storage failure looks clean

* **Source:** `services.py` `_stored_issue_rows` (`limit=200`, `except Exception: return []`).
* **Root cause:** the weekly report asks for at most 200 issues and swallows read errors; the meta
  has no cap/error marker.
* **Impact:** a large site under-reports; a corrupt database produces "no issues".
* **Severity:** medium.
* **Remediation:** explicit `truncated`/`issues_cap` metadata, a limitation on read failure, and
  counts by severity computed in SQL rather than by listing rows.
* **Acceptance:** 201 findings or a database failure yield an explicit limit, never a clean report.

### R10 — dimension order creates a duplicate identity

* **Source:** `services.py` `_metric_key`.
* **Root cause:** values are joined in request order, while Google returns keys in request order for
  the same dataset. `("query","page")` and `("page","query")` store the same data under two keys
  (they do not overwrite, so the guard cannot help).
* **Impact:** double counting for any consumer that sums by property/window; the CLI accepts any
  order.
* **Severity:** low today (no engine reader sums these tables), medium after analytics.
* **Remediation:** canonical ordered dimensions inside the dataset identity (0.16); do not change
  the existing key format outside a migration, or old rows would be orphaned silently.

### R11 — a capped response is stored without a completeness marker

* **Source:** `services.py` `_persist_gsc`; schema `accuracy` column.
* **Root cause:** rows are persisted exactly as returned; `limit`, the 50k provider cap and the
  provider's own "top rows" behaviour are visible only in response meta. Search Analytics documents
  that it "does not guarantee to return all data rows but rather top ones".
* **Impact:** a stored window can be read later as a complete total.
* **Severity:** low today, medium after analytics.
* **Remediation:** collection-run metadata (requested window, row cap, observed count, truncation,
  sampling, status) keyed to the rows; never derive absence from an unobserved key.

## Containment shipped with this PR (R1)

Decision record: `docs/decisions/ADR-0006-gsc-request-context-persistence.md`.

* Persistence is skipped for any request that is not the default web dataset:
  `type` other than `web`, any `filters`/`filterLists`, `dataState` other than omitted/`final`, and
  `aggregationType` other than omitted/`auto`. `final` and `auto` are the documented API defaults
  (`developers.google.com/webmaster-tools/v1/searchanalytics/query`), so an explicit request with
  them addresses the same rows and keeps updating the series. This avoids breaking scripts that
  pass `--data-state final`, which is the conservative reading of "default-equivalent".
* The query still returns every row it fetched; `meta.persisted` is replaced by
  `meta.persistence_skipped=gsc_query_context_not_supported` and a warning names the selectors
  (`type=image`, `filters`, `dataState=all`, `aggregationType=byPage`, …). CLI text mode prints the
  warning; agents get the code plus the warning list.
* No alternate ingestion path bypasses it: `gsc_search_analytics` (MCP) sends only
  start/end/dimensions/limit; the weekly report and the scheduler call the client directly and never
  persist; `gsc_query` is the only caller of `_persist_gsc`. Two concurrent processes cannot race a
  skipped context into the store because it never writes.
* `page` sightings are skipped together with the metrics. A sighting proves the page exists, but its
  context (e.g. an image query) is the same unrecorded fact; mixing it would be a second silent
  provenance gap.
* Non-goals of the containment: no migration, no context columns, no repair of existing rows, no
  change to the default query contract, no provider call. History written by older releases may
  already mix contexts and is not claimed to be clean.
* Known remaining limitations: dimension order still duplicates a dataset (R10); a capped response
  still stores only what it returned (R11); rows that disappear from a later response keep their old
  values; a `page`/`query` window written by an older release stays ambiguous.

## Milestone 0.16 implementation increment: GSC collection evidence

ADR-0007 introduces schema 6 isolated GSC collection snapshots and a frozen pre-v6 legacy
archive. This supersedes ADR-0006's non-default persistence containment for the authoritative
collection store. R1/R10/R11 are addressed for explicit GSC query collections; legacy readers
remain lossy and are not promoted to authoritative evidence. ADR-0016 extends collection
provenance to weekly report ingestion, including per-request failure/omission markers and
backup/restore verification. Independent failed-query audit, indexed row-level analytics,
retention and comparable series remain follow-ups. No unrelated roadmap components are delivered by this increment.

## Milestone 0.16 R2 increment: durable writes and operator reconciliation

ADR-0008 retains ambiguous claims, rejects payload conflicts, blocks distinct keys for an
unresolved action/target and refuses apply without a file-backed ledger. Schema 7 adds
operator-attested whole-operation reconciliation with an attempt-bound audit trail.
Schema 8 (ADR-0009) adds durable ordered per-URL membership, dispatch intent and receipt
evidence for automated Yandex recrawl; incomplete attempts cannot promote the parent to sent.
Schema 9 (ADR-0011) adds per-item operator attestation evidence, not release.
Schema 10 (ADR-0012) seals recovery manifests and settles homogeneous outcomes; mixed
settlement handoff is implemented in schema 11 (ADR-0013); ADR-0014 exposes explicit
provider resumption and linked no-effect retry through existing executors. Automated provider
verification and global/cross-workspace identity remain open. ADR-0010
extends the existing journal to automated Bing and IndexNow batches;
all three providers stop at the first ambiguous dispatch.
Same-day changed scheduler batches conservatively refuse. Automated indexing now uses atomic
pre-dispatch local UTC-day reservations for GSC inspection and IndexNow; the IndexNow debit and
write claim commit together. Failed/ambiguous attempts remain counted, not refunded. Provider
quota snapshots (Bing/Yandex), direct calls, transport retries and cross-workspace quotas remain
outside this local admission policy.

## Milestone 0.16 R4 increment: origin-aware page identity

Absolute HTTP(S) page identities retain scheme, hostname, nondefault port, path
and query. Originless observations are source-scoped and never inferred from GSC
or the project base URL. A verified single-origin Metrika counter can explicitly
set `providers.yandex_metrika.page_origin`. Canonical/redirect relationships are
not used as identity aliases. Multi-origin path-only counter data remains ambiguous.

## R7/R8 report-integrity increment

CWV current severity still uses the worst observed current page p75; delta and regression
compare maxima over only rows carrying both current and previous values. The separate
comparison_p75 field and partial-comparison label make the cohort explicit. Stored weekly
snapshots still require a genuine paired baseline; none is synthesized.

The open-issue query reads at most 201 rows to detect the 200-row display cap in the same
query. Report metadata distinguishes observed, capped and unavailable issue coverage;
capped counts are lower bounds, not complete severity distributions. Read failures
never masquerade as clean sites. Zero stored issues does not establish crawl coverage.

## R2 report-delivery increment

ADR-0017 / schema 12 adds committed pre-transport report attempts and operator-attested
reconciliation. A held report kind/property/channel cannot be bypassed by changing the period,
hash, locale or only-on-change flag. No SQLite transaction spans SMTP/Telegram transport.
Legacy successful delivery evidence is preserved; older and standalone writers are outside
the guarantee. No live delivery or automated provider verification.

## Component decisions

Verdicts are about the proposed component, not the milestone. "Now" means the next release wave.

| Component | Verdict | Reasoning |
|---|---|---|
| Evidence & Data Integrity Engine | **Now, small** | It is the R1/R8/R11 fix: identity, provenance and honest limits in SQLite. Not a new service. |
| Dataset identity | **Now** | Required for any analytics; the current key provably loses context. |
| URL identity engine | **Now, narrow** | R4 is a real join bug; a full canonical/redirect model belongs to 0.18. |
| Write Gate 2.0 | **Now, split** | Release-only-when-proven and payload-bound keys are defects; `unknown_outcome` is a state, not new infrastructure. |
| Persistent job engine | **0.17, narrowed** | Duplicate work is real (R3), but threads + SQLite jobs + cooperative checkpoints suffice; process isolation only if measured. |
| Modular monolith refactoring | **Continuous** | Extract per feature slice behind the existing facade; no big-bang, no mass renames. |
| Advanced crawler (ETag, pacing, traps, IPv6) | **0.18** | Cheap wins first (conditional fetch, budgets); no new dependency. |
| JavaScript rendering | **Defer / optional extra** | High cost and risk (SSRF, CPU) for a read-only audit tool; only behind an extra and after hostile-destination tests. |
| Page policies | **0.18** | Fixes R5 without guessing intent. |
| Finding verification | **0.18** | Fixes R6; depends on per-run observations, not on new storage tech. |
| Adaptive CTR | **0.19, gated** | Needs same-context history (R1) and volume; keep the static curve as fallback. |
| Anomaly detection | **0.19, minimal** | Seasonal median/MAD + EWMA first; no model zoo until a labelled evaluation justifies it. |
| Cannibalization | **0.19, minimal** | Query/page overlap first; "problem" only with evidence. |
| Internal link intelligence | **0.19** | Reuse the existing graph; relative scores only, never "Google PageRank". |
| SEO regression testing | **Promote to 0.17** | High value, deterministic, no new dependency; makes the tool useful in CI sooner. |
| SEO knowledge graph | **0.21, reduced** | Typed SQLite relations with evidence; not a graph platform, no Neo4j. |
| Semantic analysis | **0.21, optional** | FTS and lexical baseline first; embeddings only as an optional local extra. |
| Experiment engine | **0.22, protocol first** | Record hypothesis/cohorts/stopping rule and evaluate with matched cohorts; a subsystem only if usage justifies it. |
| Forecasting | **Defer** | Seasonal naive is enough to start; interval coverage must be measured. |
| Agentic SEO orchestrator | **0.23, last** | Only after deterministic services exist; no autonomous writes. |
| MCP extensions | **Incremental** | Add tools per shipped service; keep the 12 existing contracts and annotations stable. |
| Local LLM integration | **Optional only** | Must never be required for deterministic tasks; explicit consent for data leaving the machine. |

Explicitly rejected: microservices, mandatory vector DB, Neo4j, Redis/Celery, DuckDB before a
measured SQLite bottleneck, LLM-based defaults, SERP scraping, hard process isolation as a first
step, and any dependency that needs a paid account for the default path.

## 0.16 — Data integrity and reliability

- Scope: R1 dataset identity and provenance, R11 completeness metadata, R2 write ledger, R4 URL
  identity (narrow), R8 report limits.
- Dependencies: none outside the engine; schema 5 must stay readable.
- Decisions: identity is an immutable tuple + canonical JSON hash (provider, property, search type,
  ordered dimensions, canonical filters, aggregation mode, data state, schema version, timezone,
  granularity); observations are append-only, latest views are separate; missing is never zero.
- Deliverables: migration 6 with `dataset_id`/`collection_run`; repositories and backup aware;
  provenance in reports; ledger states and payload-bound idempotency keys; origin-aware page joins;
  explicit cap/error markers in the weekly report.
- Non-goals: analytics models, crawler changes, new provider integrations, Desktop release.
- Migration: additive and transactional; pre-existing rows become `legacy_unknown_context`; no
  inference of their filters; a down-migration is not required, a verified restore is.
- Compatibility: default `gsc query`, MCP `gsc_search_analytics`, schema 5 readers and backup v1
  must keep working; new columns are nullable.
- Security: no secrets in identity or logs; hashes over normalized metadata only; provider payloads
  stay local.
- Acceptance: the R1 acceptance list above; R2 crash-injection matrix; R4 origin cases; R8 cap and
  failure cases.
- Tests: migration fixtures for every supported schema, concurrent collection, partial response,
  same-context idempotency, ambiguous send, conflicting payload, origin joins, cap reporting.
- Success metrics: zero context collisions in a synthetic multi-context fixture; migration runtime
  under a second for 100k rows; restore round-trip byte-equal payload.
- Rollback: keep the old tables until the new views are validated; ship a read-only compatibility
  view; never drop columns in this milestone.
- Known limitations: provider top-row behaviour remains; unmatched legacy rows stay ambiguous.

## 0.17 — Execution infrastructure, modularity and SEO DevOps

- Scope: persistent job records with leases and cooperative cancellation (R3); incremental service
  slices; regression baselines and `check --fail-on` with SARIF/JUnit export.
- Dependencies: 0.16 (job results reference dataset/run identity).
- Decisions: SQLite job table, one store/client per worker, canonical dedup key, explicit
  `cancel_requested` vs `timeout`; synchronous facades stay; regression comparison is
  coverage-aware.
- Deliverables: `seo_job_start/status/cancel` (additive MCP tools), paginated results, regression
  baseline create/compare, deterministic exit codes, CI recipe with no credentials by default.
- Non-goals: hard thread killing, distributed workers, mandatory CI service.
- Migration: new tables only; jobs are disposable state, never a data source.
- Compatibility: existing 12 MCP tools and CLI outputs unchanged; new tools additive.
- Security: bounded staging allowlist for regression runs; explicit authorization for any write;
  no credentials in CI defaults.
- Acceptance: R3 acceptance list; seeded regression fails, unchanged debt passes, incomplete scan is
  inconclusive unless policy says otherwise; installed-wheel contract still passes.
- Tests: deadline, restart, crash, duplicate request, SQLite contention, cancellation, seeded
  regressions, baseline drift.
- Success metrics: p95 loop latency during a crawl; cancellation latency; duplicate-job rate zero.
- Rollback: disable the job engine flag and fall back to synchronous calls; regression command is
  read-only and can be removed without data loss.
- Known limitations: a cooperative cancel cannot stop a blocking socket read instantly.

## 0.18 — Advanced technical SEO

Development update (unreleased): bounded canonical and multi-origin hreflang snapshot graphs;
opt-in exact-URL policy file and actual crawl evidence for two rules, stored in existing run stats;
read-only finding lifecycle comparison with matching scope/policy and strict incomplete semantics.
Persistent issue/task reconciliation, broader rule applicability and remaining crawl features
are not yet complete.

- Scope: R5 page policies, R6 finding lifecycle and coverage, conditional fetch/pacing/budgets, trap
  detection, canonical graph and hreflang clusters, optional browser extra.
- Dependencies: 0.16 (identity) and 0.17 (run records); existing crawl rules.
- Decisions: declarative policies with `observed/violation/warning/not_applicable`; only a
  successful applicable recheck resolves; heuristics are never labelled ranking factors; the
  browser extra is optional and SSRF-checked for subresources and IPv6.
- Deliverables: policy file + CLI, per-run observations, lifecycle projection, JSON-LD/schema
  profiles, sitemap/orphan analysis, near-duplicate detection.
- Non-goals: mandatory Playwright, arbitrary agent JavaScript, ranking-factor claims.
- Migration: additive observation columns/tables; existing findings map to `detected`.
- Compatibility: current rule profile stays the default; IDs and severities of existing rules do not
  change silently.
- Security: every browser request (including subresources) goes through the public-address guard;
  CPU/RAM/wall budgets; no navigation outside scope.
- Acceptance: declared exclusions silent, undeclared ones reported; partial crawl cannot close a
  finding; hostile destinations blocked; resource limits enforced.
- Tests: local synthetic sites (raw vs rendered), intentional exclusions, redirect loops, hostile
  destinations, partial runs, budget exhaustion.
- Success metrics: false-positive rate on a labelled fixture; findings closed only with evidence;
  crawl memory ceiling.
- Rollback: rules and policies are configuration; disable a policy without a migration.
- Known limitations: rendered-DOM parity with Google is not guaranteed; JS coverage stays opt-in.

## 0.19 — Statistical SEO intelligence

Development update (unreleased): CrUX matched disjoint provider periods; read-only GSC
query/page CTR and observed page competition, fixed weekday MAD diagnostics and multi-window
CTR screening. Static default retained. The [synthetic MAD diagnostic](../research/2026-12-07-weekday-mad-diagnostic/README.md)
exposes unacceptable volatility behavior; no automated alerting or adaptive model promotion.
Actual multi-period site evaluation, calibration and further statistical models remain open.

- Scope: R7 matched-cohort CWV comparison, R9 adaptive CTR, anomaly detection, cannibalization,
  internal-link scores, opportunity ranking with uncertainty.
- Dependencies: 0.16 identity/provenance; several weeks of same-context history; walk-forward
  evaluation fixtures.
- Decisions: simplest model that beats the baseline; Beta-Binomial/empirical-Bayes shrinkage with a
  monotone curve; seasonal median/MAD + EWMA before any model family comparison; average position is
  not rank.
- Deliverables: calibrated CTR with intervals and fallback, anomaly alerts with reasons, matched
  CWV regression, opportunity scores in clicks with assumptions, negative-result reports.
- Non-goals: causal claims, automatic rollback, LLM in the numeric path, summing overlapping
  opportunity types.
- Migration: derived tables/views only; raw observations untouched.
- Compatibility: existing delta/opportunity outputs keep their shape; new fields are additive and
  the static curve remains the default until evaluation passes.
- Security: no provider data leaves the machine; synthetic evaluation fixtures only.
- Acceptance: pre-registered metrics (false-alert rate, precision/recall on injected anomalies,
  calibration/interval coverage, ranking usefulness); held-out comparison; fallback behavior.
- Tests: frozen datasets, injected regressions/anomalies, null scenarios, insufficient data.
- Success metrics: interval coverage near nominal; false-alert rate below the agreed ceiling;
  no regression in runtime.
- Rollback: feature flags per model; uncalibrated models stay off.
- Known limitations: observational association only; small sites stay below sample thresholds.

## 0.20 — Experimentation and verification

Development update (unreleased): fixed matched-pair three-window descriptive experiment,
protocol hash, pretrend/volume/confounder screens and nominal bootstrap. Synthetic dependence
diagnostic exposes serious coverage loss under shared shocks. Persistent preregistration,
cluster/time-aware inference, power and real-site validation remain open. No automatic action.

- Scope: experiment protocol (hypothesis, scope, cohorts, primary metric, MDE, window, stopping
  rule), interrupted time series and matched cohorts/difference-in-differences with pretrend checks.
- Dependencies: 0.19 statistics; 0.16 provenance for clean baselines.
- Decisions: report association, not guaranteed causality; verify the technical fix separately from
  traffic impact; no automatic deployment or rollback.
- Deliverables: experiment record, evaluation report with intervals, confounder checklist.
- Non-goals: site-specific model retraining without a completed valid experiment.
- Migration: new tables only.
- Compatibility: read-only additions to reports.
- Security: no PII in cohorts; no external upload.
- Acceptance: known-effect and null synthetic scenarios; bias diagnostics; inconclusive outcome for
  insufficient power; no selective reporting.
- Tests: synthetic uplift, null, seasonality, concurrent release.
- Success metrics: calibration of intervals; experiment completion rate.
- Rollback: experiments are data; stop evaluating without touching observations.
- Known limitations: algorithm updates and seasonality can never be fully controlled.

## 0.21 — Knowledge graph, semantics and optional agentic layer

Development update (unreleased): bounded typed same-origin crawl evidence graph
with exact run provenance and historical local resolution receipts. Derived read-only
query, not a persistent graph index. A fixed synthetic FTS5 lexical retrieval baseline
and optional loopback evaluation now exist; real embedding quality remains unmeasured.
A separate immutable FTS5 graph artifact and provenance search are implemented.
Deterministic review catalogue and opt-in local model selection exist; autonomous
execution, multi-graph indexing and independent real-model evaluation remain open.

- Scope: typed SQLite relations with evidence edges, FTS search, optional local embeddings,
  read-only Git/CMS metadata, optional LLM adapters (OpenAI-compatible, Ollama, LM Studio,
  llama.cpp) with explicit consent.
- Dependencies: 0.16–0.20 shipped; a demonstrated query that plain SQL cannot answer cheaply.
- Decisions: graph is a set of relations with source/timestamp/confidence, not a platform; FTS and a
  lexical baseline first; prompts treat fetched content as untrusted; no autonomous external writes;
  budget tokens, iterations, tool calls, quotas and wall time.
- Deliverables: relation schema and provenance queries, semantic duplicate/gap reports compared with
  the lexical baseline, typed action plans with human approval and independent verification.
- Non-goals: mandatory cloud embeddings, mandatory LLM, invented GEO/AEO rankings, SERP scraping.
- Migration: additive; graph rows are derived and rebuildable.
- Compatibility: existing MCP contracts unchanged; new tools only after the service is stable.
- Security: prompt-injection and tool-escalation tests; no data leaving the machine without consent;
  write authorization stays separate.
- Acceptance: reproducible provenance queries; no cross-origin joins; graph retention/backup tests;
  offline mock agents; budget exhaustion; unknown evidence handled honestly.
- Tests: adversarial prompts, unknown evidence, budget exhaustion, duplicate actions, schema drift.
- Success metrics: semantic suggestions beat the lexical baseline on a labelled fixture; zero
  unapproved writes.
- Rollback: delete derived tables; deterministic features keep working without any model.
- Known limitations: embeddings and LLMs are optional and may be unavailable offline.

## 1.0 — Stable platform and verification gates

Maintain the CLI/MCP/desktop compatibility matrix, versioned evidence schema, migration and restore
fixtures, release-artifact smoke tests, optional-dependency matrix and reproducibility docs. Add
dev-only property tests (Hypothesis), targeted mutation testing, crash injection, concurrency stress,
provider replay with synthetic data, offline MCP transport tests and adversarial SSRF tests. Track
performance on synthetic 100/1k/10k/100k URL sites: requests/sec, peak RAM, DB size, wall time,
cancellation latency and coverage; benchmark before choosing thresholds. Avoid expensive mandatory
CI; use bounded PR gates plus scheduled offline deep evaluation. Optional local observability with
structured run IDs and redacted logs; no telemetry by default. Desktop synchronization requires a
separate coordinated PR, contract test and pinned engine update.

## Definition of done and agent handoff

Work one wave at a time, one focused PR per coherent change after this umbrella draft. First write a
failing regression test and confirm it fails for the expected reason; then implement and verify.
Keep every hard invariant in `AGENTS.md`. Record alternatives, assumptions, metrics and negative
results. Update docs and generated artifacts together; never hand-edit generated schemas. Do not mark
a milestone shipped because its specification exists. Run:

    uv sync --locked --extra dev
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    uv run --locked mypy src
    uv run --locked pytest -q -m "not live and not network"
    uv run --locked python -m lv24_seo.mcp.registry --check
    uv build

Verification of this review (2026-12-01): the R1 reproduction fails on the reviewed baseline and
passes with the containment; the tests use different metric values per context so a reintroduced
defect is detected. The full local pipeline above and the GitHub Actions matrix were executed on
final PR head; results are recorded in the PR body. No live provider call, real quota, deployment or
Desktop review was performed.
