# Local HTML regression gate (development)

The first deterministic regression slice uses two local UTF-8 HTML snapshots
of the same page. It does not crawl a site, open a database, contact providers,
execute JavaScript, create a baseline on its own, or check an actual HTTP response.

```bash
lv24-seo geo regression --baseline baseline.html --candidate candidate.html --fail-on medium --json
```

The versioned profile `single_page_markup_v1` reuses five existing crawl rules:
title-missing, meta-description-missing, h1-missing, image-alt-missing and
image-loading-conflict. Counts are compared per rule; a new finding or an increase
in its count blocks the gate at the selected severity or higher. A reduced count
is not evidence that a specific issue or URL was resolved. Existing unchanged
findings do not block this regression-only gate. Use the same engine version
and reviewed baseline for reproducible comparisons.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | No new/increased finding meets the threshold in the fixed profile. |
| 6 | Regression detected at or above the threshold; valid observations (`ok: true`). |
| 5 | Incomplete structural evidence; no pass is possible (`ok: true`). |
| 2 | Invalid input (missing file, over size limit, unsupported encoding). |
| 1 | Unexpected failure. |

The JSON envelope includes `data.state`, per-rule counts, blocking rule IDs,
source SHA-256 and byte lengths, and `meta.gate_exit_code`. Exit 6 belongs to this
command only. The existing global envelope exit-code mapping is unchanged.
The default threshold is medium; high and low are also supported.

Both documents must have explicit html/head/body and matching tags. The guard
does not implement browser error recovery or full HTML validation. Valid HTML
with omitted optional end tags or self-closing non-void foreign elements can
therefore return unknown. The caller must establish that both artifacts describe
the same intended page; the gate cannot establish that identity from HTML alone.
Each input is bounded to 500000 bytes. Counts reflect the current rule
implementations, not measured LCP, accessibility conformance, search rankings
or site-wide issue coverage. No source body or file path is included in results.

A CI job can generate candidate.html from its build, retrieve a reviewed
baseline.html from version control, and invoke the command without credentials.
Use shell exit status as the gate; archive the JSON evidence for review.
Do not auto-update the baseline when the gate fails.

This is the first offline regression slice of the evidence-first roadmap.
Site-level crawl baselines, coverage-aware issue lifecycles, schema eligibility,
SARIF/JUnit export and MCP/Desktop integration are separate future slices.
