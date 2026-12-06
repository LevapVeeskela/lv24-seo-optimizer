# Heading topic candidates and competitor gap (development)

```bash
lv24-seo geo topics --manifest topics.json --strict --json
```

Manifest version 1:

```json
{
  "version": 1,
  "site": {
    "origin": "https://example.com",
    "pages": [
      {"url": "https://example.com/a", "headings": ["Technical SEO crawl audit"]},
      {"url": "https://example.com/b", "headings": ["Technical SEO crawl reports"]}
    ]
  },
  "competitors": [
    {
      "origin": "https://other.example",
      "pages": [
        {"url": "https://other.example/a", "headings": ["Schema eligibility checklist"]}
      ]
    }
  ]
}
```

Supply observed headings from authorized snapshots or exports. Null means
unavailable; [] means observed empty. Page URLs must be unique after existing
graph normalization and on the declared origin. Queries and trailing slashes
remain distinct. Limits: 500 total pages, 5 competitor inventories, 30 headings
per page, 300 characters per heading and 2 MB input.

The fixed profile normalizes Unicode with NFKC, casefold and alphanumeric word
extraction. Own pages are grouped by deterministic greedy complete-link Jaccard
similarity of heading tokens (at least 0.6 and 3 shared tokens for every pair).
Han-containing tokens use overlapping character pairs. Grouping order is
normalized URL order; singletons remain unassigned. This is a lexical candidate
grouping, not semantic clustering or translation.

Gap candidates are exact normalized heading phrases observed on competitor
pages but not in supplied own headings. If any own inventory is unknown, the
own state is unknown. Otherwise it is not_observed_in_supplied_pages, not a
claim that the site lacks the topic. No keyword volume, ranking, search intent
or actual citation data is implied.

Output includes manifest SHA-256, counts, up to 100 groups and 100 gap phrases,
up to 5 example URLs per gap and 20 shared tokens per group. Strict exit 5 flags
unknown sources or capped group/gap output; exit 0 does not prove site coverage.
No network, provider requests, SQLite changes, new dependency or automatic
publishing. Native crawler export and embedding-backed semantic evaluation
remain separate integrations.
