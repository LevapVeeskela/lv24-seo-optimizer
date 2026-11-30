# ADR-0006 — GSC request context is not persisted until dataset identity exists

**Status:** accepted (2026-12-01)

## Context

`gsc query` stores Search Analytics rows in `metric_daily`/`metric_windows` under the natural key
`(property_id, source, date|window, scope, key, metric)`. The key has no room for the request
context: search type, filters, filter lists, data state and aggregation. Google treats those as
different datasets, so an `image` query, a filtered subset, fresh (`dataState=all`) data or a
`byPage` aggregation writes the same rows as the default web query and silently overwrites it.

The defect was reproduced on 0.15.4: a default window (`clicks` 10.0/5.0 for two queries) was
replaced by an `image` query returning 1.0/2.0 under the same keys, in both `metric_windows` and
`metric_daily`.

A correct fix needs a dataset identity (context tuple, canonical hash, collection-run provenance)
and therefore a schema migration with backfill semantics. That is a 0.16 milestone, not a patch.

## Decision

Until dataset identity exists, persist **only the default web dataset** and refuse the rest:

1. Persist when `type=web`, no filters or filter lists, `dataState` omitted or `final`, and
   `aggregationType` omitted or `auto`. `final` and `auto` are Google's documented defaults, so an
   explicit request with them addresses the same rows as omitting them; blocking them would drop
   the history of scripts that pass the safe value.
2. Every other selector returns its rows normally but writes nothing. The response carries
   `meta.persistence_skipped="gsc_query_context_not_supported"` (and no `meta.persisted`) plus a
   warning that names the selectors. `warnings[]` already reaches humans in CLI text mode and
   agents in JSON.
3. Page sightings are skipped with the metrics: the sighting shares the unrecorded context.
4. No migration, no column, no repair of historical rows. Mixed history written by earlier
   releases is documented as ambiguous, not silently reinterpreted.

## Consequences

* Default CLI queries, MCP `gsc_search_analytics`, the weekly report and the scheduler are
  unchanged; only non-default CLI selectors lose persistence, visibly.
* The local history stays trustworthy for the dataset the engine actually claims; analytics that
  need other contexts wait for 0.16.
* Remaining schema 5 limitations are explicit: dimension order creates a second key for the same
  dataset, a capped response stores only the rows it returned, and rows dropped from a later
  response keep their old values.

## Rejected

* **Add context columns now.** A migration plus identity design cannot be reviewed and validated as
  a containment patch; a wrong backfill would be worse than the defect.
* **Skip only when the request is "obviously" different.** Any judgement beyond the documented
  defaults risks two datasets sharing one key.
* **Persist with a warning.** The overwrite would already be committed; a warning cannot undo it.
