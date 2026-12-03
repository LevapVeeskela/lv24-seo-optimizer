# ADR-0007: GSC collection evidence and request identity

Status: proposed in milestone 0.16; supersedes ADR-0006 containment for new collection storage.

## Context

Schema 5 metric keys omit search context, dimension layout and collection completeness.
The earlier containment rejected non-default persistence; it could not repair earlier records.
No current in-engine GSC analytics consumer depends on the legacy tables for historical reports.

## Decision

Use an additive SQLite migration 6: canonical immutable DatasetIdentity (identity format 1,
provider/property, sorted dimensions, search type, validated AND filters and list membership,
data state, requested aggregation, granularity, provider time basis), hashed as SHA-256.
Normalize only documented omitted/default selectors; preserve expression case. Store requested
dimension order and effective response aggregation separately. A successful query persists the
normalized provider rows as one immutable JSON collection with the requested date window,
fetch metadata, cap, count, limitations, truncation and coverage. Exact evidence replay is
idempotent via content hash; different fetches remain separately inspectable. No multi-run row
merge or inferred zeros. Collection writes and default legacy projection are one transaction.

Archive existing GSC daily and window rows in gsc_legacy_metrics with legacy_unknown_context;
preserve original values and accuracy (including unknown granularity). Existing metric tables
and default-query projection remain unchanged for compatibility; they are not authoritative
for analytics and may contain stale/mixed history. Non-default queries do not touch them.
The new response meta.collection identifies evidence; meta.persisted retains its prior meaning.

## Alternatives

Rebuilding metric PKs would disrupt older readers and lose run-level response boundaries.
Encoding the request context into the existing key would silently break old queries.
A separate collection table preserves both provenance and compatibility without dependencies.

## Limits and follow-up

Coverage is truncated or provider_limited, never complete. Effective aggregation may be absent,
and consumers must compare it explicitly. This records successful explicit gsc_query responses;
weekly report internal fetches, failed attempts, retention policy, indexed row-level analytics,
latest comparable series and user-facing history browsing are not implemented in this change.
The existing legacy metric projection is not repaired or promoted to authoritative evidence.
Rows may include search queries/URLs, already present in provider responses; stored locally
and included in backups. Collection history grows with each fetch, so retention and storage
benchmarks are a follow-up before high-frequency bulk ingestion.
Older engines can read their existing tables; restoring a v6 backup on a v5-only engine may
require an engine upgrade. Do not downgrade a live database. No external provider write.

## Verification

Synthetic fixtures demonstrate distinct contexts, default and dimension-order equivalence,
partial refresh isolation, exact replay, migration preserving data, and transactional rollback.
Run locked lint, type, offline, schema and artifact checks; require CI before merging.
