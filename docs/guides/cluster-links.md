# Editorial cluster link audit (development)

```bash
lv24-seo geo clusters --manifest clusters.json --strict --json
```

This offline profile takes an explicit editorial plan plus observed links. Example:

```json
{
  "version": 1,
  "origin": "https://example.com",
  "hubs": {"SEO": "https://example.com/guide"},
  "pages": [
    {"url": "https://example.com/guide", "cluster": "SEO", "links": ["https://example.com/article"]},
    {"url": "https://example.com/article", "cluster": "SEO", "links": null}
  ]
}
```

All pages must have unique normalized absolute URLs on the declared origin and
belong to an explicitly named cluster with a declared hub. Queries and trailing
slashes stay distinct; default ports and fragments are normalized using the
existing graph helper. Link lists are the caller's observed inventory of absolute
HTTP(S) URLs, or null if not observed. An empty list means observed empty.
External link entries are counted separately; duplicate internal edges collapse.

The expected topology is a bidirectional link between each hub and its spokes.
The report separates observed edges, missing edges from observed source lists,
and unknown edges from unavailable source lists. It also reports cross-cluster
edges, targets outside the manifest and pages with zero observed inbound links.
None of these establish a live-site orphan or a ranking effect. No automatic
topic inference, arbitrary score, automatic linking or provider requests.

Inputs are limited to 2 MB, 500 pages and 50,000 link entries. Output includes
SHA-256 of the supplied manifest. Strict exit 5 flags any unknown link inventory;
exit 0 only describes completeness within the supplied manifest and does not
mean there are no missing edges. Invalid input exits 2. This does not fetch or
verify the input, automatically export crawler snapshots, or infer semantic
similarity. Those are follow-up integration slices.
