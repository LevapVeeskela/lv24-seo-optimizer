# Literal JSON-LD regression gate (development)

```bash
lv24-seo geo schema-regression --baseline before.html --candidate after.html --json
```

Compare two local UTF-8 HTML snapshots of the same intended page. The versioned
profile `literal_jsonld_v1` counts declarations of the 15 literal types covered by
the existing LV24 Article, Event, Organization and common Schema.org rule families.
It also counts nodes with findings from those existing field checks, except
Organization, which is a site-wide rule and is not applicable here. Multi-type nodes
are inspected independently for each supported type. No remote context expansion,
entity merging, nested property traversal, Microdata or RDFa validation is attempted.

Any decreased declaration count or increased count of incomplete nodes blocks the
gate (exit 6). No observed regression in this profile returns 0. Unknown evidence
returns 5, invalid input 2. Invalid JSON, duplicate keys, unsupported graph shapes,
external JSON-LD scripts and incomplete explicit HTML produce unknown rather than
a clean bill of health. Empty/no inline JSON-LD is a valid observation of zero
declarations, not proof of no structured data. At most 500000 bytes per input,
100 active JSON-LD blocks and 1000 visited graph items, with depth limits.

The output includes per-type counts, blocking types, hashes and source byte
lengths; it never includes raw schema content. Counts do not identify which entity
was removed or changed. Literal type names are not expanded aliases or IRIs.
Existing LV24 checks are heuristic field-presence rules, not a normative or
current search-provider rich-result eligibility specification. No claims of
actual rich results, ranking or source trust. No network, DB or new dependency.

This extends the offline HTML regression workflow; review baselines independently
and never auto-update a baseline in response to a gate failure.

The same [CI report formats](html-regression.md#ci-report-formats) are available: SARIF and
JUnit XML preserve the gate's exit status and report unknown evidence as non-passing.
