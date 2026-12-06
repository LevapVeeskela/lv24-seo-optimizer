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
publishing. Native crawler export remains a separate integration.


## Optional supplied embeddings (manifest version 2)

Keep the version 1 site and competitor inventories. Set version to 2 and add
these three fields (synthetic example for the two site URLs above):

```json
{
  "embedding_model": "local-model-name-and-revision",
  "embedding_dimensions": 2,
  "embeddings": {
    "https://example.com/a": [1.0, 0.0],
    "https://example.com/b": [0.9, 0.43589]
  }
}
```

Use real, consistently derived heading embeddings from a single model and
revision. This tool consumes vectors; it does not run an encoder, verify
model identity or compare competitor embeddings. Each normalized own URL
must have an entry. Null denotes unavailable evidence and is required for
unknown or empty heading inventories. Vectors must be finite, nonzero numeric
arrays of a common dimension (2–1024); the existing 2 MB and 500 page limits
still apply. No dependency, API call, model download or database change.

The profile supplied_embedding_topics_v2 uses deterministic URL-order greedy
complete-link cosine >= 0.8, with the minimum pair score for each group.
Singletons and unknown vectors are unassigned. Unknown vectors are reported
separately and strict exit 5 flags incomplete evidence. Competitor gaps remain
the version 1 exact-phrase evidence, not semantic absence. A score is a
candidate similarity signal, not calibrated topic equivalence.
Both CLI and MCP topics mode accept the same opt-in manifest.


## Optional local inference

With a trusted embedding model already loaded in a local OpenAI-compatible
server (for example LM Studio), use a version 1 manifest:

```bash
lv24-seo geo topics --manifest topics.json --local-embedding-model MODEL_ID --strict --json
```

The default endpoint is http://127.0.0.1:1234/v1/embeddings; select another
local port with --local-embedding-port. No arbitrary host, proxy, redirect,
API key, remote fallback, model install or model loading is performed by LV24.
Only opt in if the loopback server is trusted: it receives normalized own
heading text, never competitor text, URLs or workspace credentials. The server
must return the requested model identifier, indexed numeric vectors of one
dimension, and an uncompressed response. Each request contains at most eight
pages; at most 64 nonempty own inventories per invocation, 512 KB per response,
a 120-second request-loop deadline and bounded connection/read timeouts.
The generated v2 manifest must fit its existing 2 MB budget. No vectors are
written to disk or returned in the analysis output. Network/response errors
fail closed without fallback; unknown source headings remain unknown.
The result records source and generated manifest hashes and actual request count.
This mode is CLI-only; MCP remains offline with supplied vectors.
