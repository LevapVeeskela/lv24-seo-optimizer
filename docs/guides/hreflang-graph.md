# Hreflang declaration clusters (development)

```bash
lv24-seo geo hreflang --manifest multilingual.json --strict --json
```

A version 1 manifest contains an explicit list of 1..10 HTTP(S) origins and
1..500 same-scope URL/HTML snapshot records, with null for missing snapshots.

```json
{
  "version": 1,
  "origins": ["https://example.com", "https://example.ru"],
  "pages": [
    {"url": "https://example.com/en/", "html": "<html><head><link rel='alternate' hreflang='en' href='/en/'><link rel='alternate' hreflang='ru' href='https://example.ru/ru/'></head><body></body></html>"},
    {"url": "https://example.ru/ru/", "html": null}
  ]
}
```

The manifest is bounded to 2 MB, each snapshot to 500000 UTF-8 bytes and 50
alternate declarations. Only explicit direct-head link rel=alternate elements
with hreflang are examined. The supported syntax is a conservative language
(2-3 ASCII letters), optional script (4 letters), optional region (2 letters or
3 digits), or x-default; lowercase comparison is used, not registry validation.
Unsupported values, duplicate attributes, malformed explicit HTML and ambiguous
relative URLs with base href leave the source unknown. Absolute and supported
relative HTTP(S) targets preserve distinct paths and queries.

Each page exposes observed locale targets, duplicate declaration count via the
total and distinct rows, conflicting locales, self locales and x-default
presence. Edges distinguish self, reciprocal, missing_return, unknown_target,
unlisted_target and outside_origins. Return locale is compared only to observed
source self locales (excluding x-default); no inferred language identity.
Canonical states and targets reuse the static canonical observer; a non-self
declaration is evidence, not proof of an invalid language variant.
Weakly connected components describe observed connectivity, not translations
or search-engine clusters. Conflicting observed locale-to-target assignments
inside a component are advisory; absent x-default is not a mandatory error.

Strict exit 5 indicates incomplete observations (including unresolved
canonical evidence), 2 invalid input, 0 an observed manifest-scoped graph.
Observed inconsistencies alone do not turn an evidence gate into a policy
gate. Snapshot and manifest SHA-256 bind supplied inputs, not verified HTTP
responses. No network, DB, writes, HTML disclosure, new dependency or MCP tool.
HTTP Link headers, sitemap alternates, actual indexability and search-engine
selection are outside this profile. Review URLs before sharing.
