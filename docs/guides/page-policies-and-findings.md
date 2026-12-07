# Explicit page policies and finding observations (development)

The existing crawl profile and issue rules remain the default. Opt in to the
narrow technical evidence collector on a real crawl:

```bash
lv24-seo crawl --start https://example.com/ --max-urls 100 --finding-observations --json
lv24-seo crawl --start https://example.com/ --max-urls 100 --page-policy policy.json --strict --json
```

A policy file automatically enables the collector. It is an explicit version 1
JSON file with one origin and exact URL records, e.g.:

```json
{
  "version": 1,
  "origin": "https://example.com",
  "pages": [
    {
      "url": "https://example.com/filter",
      "expected_indexability": "noindex",
      "canonical_behavior": "target",
      "canonical_target": "https://example.com/catalog"
    },
    {
      "url": "https://example.com/catalog",
      "expected_indexability": "indexable",
      "canonical_behavior": "self",
      "canonical_target": null
    }
  ]
}
```

The file is capped at 2 MB and 500 entries. All four row fields are required.
Indexability values: any, indexable, noindex. Canonical behaviors: any, self,
target; target requires an explicit absolute HTTP(S) URL other than the source.
Other behaviors require null. A row must declare at least one expectation.
No wildcards or implicit exceptions. The start origin must match the policy;
normalized duplicate URLs, fragments, ambiguous URLs and unknown fields fail
before the fetcher starts. Paths, trailing slashes and queries stay distinct.
The normalized policy and crawl settings (user agent, robots flag) are hashed.

The collector operates only on actual, successful exact-identity HTTP 200
text/html responses, with no redirects/downgrade/error. HTML must be explicit
UTF-8 (or ASCII without charset), at most 500000 bytes, structurally observed
by the explicit-tag guard. Direct-head generic robots directives and simple
X-Robots-Tag tokens are observed; unsupported/conflicting directives remain
unknown. Agent-specific meta tags, CSS, JS and actual provider indexability
are outside this profile. Canonical declarations use the same static observer
as geo canonicals. The two existing rules are independently cross-checked:
noindex-on-200 and canonical-mismatch. Only agreement between the narrow
fact and the legacy rule establishes pass/fail. Missing canonical is not an
applicable pass for canonical-mismatch.

A matched intentional noindex or exact intended canonical target suppresses
only that new corresponding finding in the opt-in crawl. Unmatched, unknown
or undeclared findings retain the default rules and severities. Separate
policy_checks report observed, violation, unknown or not_applicable; a
declared expectation that is absent or mismatched appears there even when
the legacy rule has no finding. Policy violations are not new persisted
issue-rule IDs. Existing issue/task states, including accepted/ignored,
are not changed by policy suppression. No policy is inferred from absence.

The standard crawl still persists pages/issues/runs. The bounded
data.finding_observations object (500 URLs, 1.5 MB compact row budget) stores
per-rule pass/fail/not_evaluated/suppressed, snapshot hashes, canonical and
generic robots facts, policy check states and coverage counts. No raw HTML
or raw headers are stored. The same object is recorded in existing runs.stats_json,
with its fingerprint; no new DB schema or provider write. The run ID is in
meta.finding_run_id (null if no store); the human summary prints it.
Unknown, omitted, blocked, redirected, unvisited policy URLs or partial crawl
evidence prevent a complete scope. Strict exit 5 denotes incomplete evidence;
it does not fail on observed policy violations alone. A complete scope means
the narrow collected inventory, not the entire site.

## Read-only lifecycle comparison

```bash
lv24-seo report finding-lifecycle --previous-run 12 --current-run 13 --strict --json
```

Select two increasing, non-overlapping crawl runs from the existing configured
workspace DB. Both must contain this observation profile, match property,
origin, explicit start, normalized policy hash and crawl settings hash.
The reader uses one query-only read transaction, bounds stored stats to 2 MB
per run and validates fingerprints, identities, facts, policy consistency and
coverage counts. Old runs without evidence are unavailable rather than clean.

Projection states: detected, still_present, not_observed, resolved, regressed,
suppressed. A previous failure resolves only with an explicit applicable pass
in a complete current scope. A partial current run or missing URL cannot
resolve it; old partial evidence can establish a previous failure, but the
comparison stays partial. A current failure after a previous pass or suppression
is regressed; repeated failure is still_present. A matching policy is suppressed.
This is a pairwise report, not a write to the issue/task ledger; automatic task
reconciliation and other rules remain separate work. Strict partial exits 5.
Fingerprints verify internal consistency, not authenticated HTTP provenance.
Review URLs and query parameters before sharing reports. No network, migration,
new dependency or MCP tool in the read-only comparison.
