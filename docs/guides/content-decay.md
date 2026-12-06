# Observed page traffic decline (development)

The command compares two immutable GSC page-only observations already stored in the workspace.
It measures observed lost clicks, not a causal diagnosis of content decay.

Collect two adjacent equal-length windows with the same property, search type, filters, cap,
final data state and byPage aggregation. For example, on an authorized configured workspace:

```bash
lv24-seo gsc query --start 2026-11-01 --end 2026-11-07 --dimensions page --limit 500 --data-state final --aggregation byPage --json
lv24-seo gsc query --start 2026-11-08 --end 2026-11-14 --dimensions page --limit 500 --data-state final --aggregation byPage --json
```

These collection commands contact GSC and store local observations. Record each response's
`meta.collection.collection_id`, or discover saved IDs without contacting a provider:

```bash
lv24-seo report collections --limit 100 --offset 0 --strict --json
```

The catalog lists metadata candidates across the configured workspace: collection and dataset IDs,
date windows, fetch timestamp, coverage, requested row cap and observed count. It excludes
non-final, non-page-only, sampled and non-byPage metadata. It never loads metric rows, creates
a database or migrates it. Missing or unreadable evidence is an error, not an empty catalog.
Pagination (limit 1..500, offset 0..1000000) is ordered by fetch timestamp and collection ID
descending. Strict exit 5 means more matching metadata exists; a subsequent page may change
if another process stores collections. Selection is provisional: choose equal dataset IDs and row
caps, and adjacent equal windows; the comparison validates the complete evidence independently.

Then compare using:

```bash
lv24-seo report content-decay --previous PREVIOUS_COLLECTION_ID --current CURRENT_COLLECTION_ID --json
```

The comparison itself is offline: it reads the existing SQLite database in read-only mode,
without running migrations, creating a database, or contacting providers. SQLite may require
access to its WAL/SHM sidecars. It verifies both collection and dataset fingerprints, exact
request identity, row cap, actual byPage aggregation, final state and adjacent equal date
windows. It does not merge query/page aggregates, substitute legacy projections, or infer
zero from an absent row. Missing or incompatible evidence is rejected.

Default filters: at least 10 previous clicks, 100 previous impressions, and a drop of 20%.
Override with `--min-previous-clicks`, `--min-previous-impressions` and `--min-drop-pct`.
Candidates are ordered by observed lost clicks, then relative drop, then exact URL.
`--limit` (1..500) controls the output, not collection coverage. Both input collections
are bounded to 50000 rows and 32 MiB of serialized evidence each.

Results carry exact collection IDs, windows, fetch timestamps, coverage, matched and unmatched
page counts, the thresholds and candidate observations. An explicitly observed zero is usable;
an unobserved page is not. Known truncation, unmatched keys or a result cap trigger partial
exit 5 with `--strict`. Even uncapped GSC observations are provider-limited; `meta.complete`
remains false. A strict exit 0 does not prove complete site coverage. Seasonality, demand,
ranking, migrations and other possible causes are not controlled. The comparison never
recommends a live write or promises recovered traffic.

No new dependency, schema version or MCP tool in this slice. Desktop catalog integration is
separate and requires a published engine contract.
