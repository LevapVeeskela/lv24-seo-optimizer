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


## Offline link topology and orphan candidates (development)

Extract the original `data.observations` object from a saved crawl JSON response without
changing its contents. For example, using Python (the same command works in PowerShell
and bash):

```bash
python -c "import json; from pathlib import Path; p=json.loads(Path('crawl.json').read_text(encoding='utf-8-sig')); Path('observations.json').write_text(json.dumps(p['data']['observations'],ensure_ascii=True),encoding='utf-8')"
lv24-seo geo orphans --observations observations.json --root https://example.com/ --strict --json
```

The command consumes the native `crawl_observations_v1` object (not the whole CLI envelope),
validates its canonical SHA-256, page and coverage counts, URLs, uniqueness and inventory
bounds, then computes `observed_link_topology_v1`. No new crawl, workspace DB, provider
request or file write occurs. Inputs are limited to 2 MB, 500 pages and 1000 links/page.
The hash establishes internal consistency, not authenticated provenance.

For every listed URL the result contains distinct same-origin inbound source count, whether
its outgoing links were observed, shortest observed hop depth from the explicit root (or null),
reachability and a classification:

- `root`: the explicit root has an observed link inventory.
- `reachable`: a positive observed link path from the root, even if the target was not fetched.
- `orphan_candidate`: no inbound source and no path from the root within a closed, non-truncated
  export; self-links do not count.
- `disconnected_candidate`: observed inbound links exist, but no path from the root within that
  export (for example an isolated cycle).
- `unknown`: negative evidence is insufficient.

If the root is absent or unobserved, the crawl/export is truncated (even for heading-only
limitations), or a same-origin target lies outside the export, negative classifications
are withheld. Positive links and paths remain usable. Strict mode exits 5 for these incomplete
results, 2 for invalid input, and 0 for a complete export-scoped evaluation, including when
candidates are found. There is no automatic baseline/root selection, redirect resolution,
or assertion that the site is fully covered. A candidate is not proof of indexability,
a ranking problem, or a live-site orphan. Review query parameters before sharing output.
`meta.complete` is export-scoped; `data.site_wide_complete` is always false.

No new schema, dependency or MCP tool. Desktop integration requires a published contract.
