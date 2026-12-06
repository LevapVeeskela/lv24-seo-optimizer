# Native crawl observations (development)

```bash
lv24-seo crawl --start https://example.com/ --max-urls 100 --observations --json
```

The optional flag adds data.observations to the existing crawl envelope. It exports
recovered title and H1-H3 text and normalized links from this run only, plus
unvisited sitemap URLs with null inventories. Failed, redirected, non-HTML and
capped rows remain unknown. No historical reconstruction from title hashes.
The existing crawl operation still persists pages and issues normally; no new
schema, provider writes, additional network requests or files are created.

The profile is limited to 500 URLs, 30 headings of at most 300 characters per
page, 1000 links per page and a 1.5 MB compact JSON row budget. It reports omitted
and unknown counts, crawl incompleteness, limits and a canonical evidence hash.
Strict crawl mode flags partial exports. The tolerant parser recovers static
markup, not browser-rendered or verified complete content. URL query strings
and heading text can be sensitive; review before sharing.

For geo topics, adapt each exported page to {url, headings} in a site inventory.
For geo clusters, add editorial cluster assignments and hubs and adapt
each page to {url, cluster, links}. Preserve nulls and retain the original
export and its coverage metadata alongside any derived manifest. Never use
a partial export to assert site-wide content absence or orphan status.
