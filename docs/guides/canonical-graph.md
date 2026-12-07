# Canonical declaration graph (development)

```bash
lv24-seo geo canonicals --manifest snapshots.json --strict --json
```

The version 1 input contains one explicit origin and 1 to 500 records with an absolute
same-origin URL and UTF-8 HTML string, or null when the snapshot is unavailable.

```json
{
  "version": 1,
  "origin": "https://example.com",
  "pages": [
    {"url": "https://example.com/a", "html": "<html><head><link rel='canonical' href='/b'></head><body></body></html>"},
    {"url": "https://example.com/b", "html": "<html><head><link rel='canonical' href='/b'></head><body></body></html>"}
  ]
}
```

The manifest is bounded to 2 MB, each HTML snapshot to 500000 UTF-8 bytes and
50 canonical declarations. Snapshot SHA-256 and manifest SHA-256 bind the output
to supplied inputs, not to an independently verified HTTP response. No raw HTML,
asset download, provider request, DB, or file write. Only literal direct head
link declarations are observed, not HTTP Link headers, browser DOM or search
engine-selected canonicals. The same explicit-tag structural guard as regression
is used; malformed markup and unsupported targets are unknown. Relative links
resolve against the supplied URL; a base href plus a relative target is unsupported.
Fragments, non-HTTP targets, ambiguous attributes and invalid hrefs are unknown.
URL normalization preserves distinct paths and query variants; duplicate snapshot
identities are rejected.

Declaration states: unknown, no_declaration, self, single, conflicting.
Distinct normalized targets are retained, and duplicate declarations of one target
are counted separately. Self is a terminal observation, not a cycle.
Traversal follows only a single unambiguous declaration and stops at self,
no_declaration, unknown, conflicting, unlisted_target or external_target.
Observed cycles of multiple URLs are deduplicated; members and pages leading into
cycles are distinguished. Hops counts traversed non-self edges, including edges
to unlisted or outside-origin targets. A terminal URL is the point where observation
stops, not a selected or verified canonical. Intentional consolidation is not a defect.

Strict mode returns 5 if any paths end in unknown, conflict or an unlisted/external
target; returns 0 for an observed graph with resolved observation endpoints, including
cycles. It is an evidence completeness gate, not a policy gate. Invalid manifests
return 2. Completeness is manifest-scoped and site_wide_complete is always false.
URLs may contain query parameters; review before sharing. No new dependency,
schema, or MCP tool. Desktop integration requires a published contract.
