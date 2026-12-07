# Cooperative crawl cancellation

Opt in when invoking the CLI:

```bash
lv24-seo crawl --start https://example.com/ --max-urls 1000 --cooperative-cancel --observations --finding-observations --json
```

Ctrl+C sets a single-use stop token in the CLI main thread; the previous
SIGINT handler is restored in a finally block. Python callers can pass
`cancellation=CrawlCancellation()` to SeoService.crawl_and_store and call
`cancel()` from another thread. This is synchronous cooperative cancellation,
not a new remote cancellation endpoint. No global handler is installed by
library code. Without opt-in, existing behavior is unchanged.

Native Fetcher checks before DNS, before and after pacing, before redirect
requests, on response headers and between received body chunks. Retry-After
and Crawl-delay waits poll at 50 ms intervals. No incomplete response body is
parsed or stored. The service stops scheduling pages and sitemap fetches when
the flag is observed. A cancelled acquisition has summary/meta cancelled=true,
truncated=true, strict exit 5 (even without --strict), stored run status partial
and incomplete opt-in evidence exports. Previously committed page rows for
interrupted/unvisited URLs are not overwritten. Completed pages and findings
are analyzed and persisted through the existing atomic transaction.

This is not a hard end-to-end deadline. DNS, socket connect/read, parser,
CPU-bound rule evaluation and SQLite commit are synchronous. A stop request
cannot forcibly interrupt a blocking OS call. There is a small race between
a checkpoint and the next transport call. The acquisition phase ends before
final graph/rule analysis; a late SIGINT during finalization does not retroactively
mark a completed acquisition cancelled. Allow finalization to finish; repeated
SIGINT while the scoped handler is active only requests the same stop.
Forced termination may lose the in-memory observations; transaction recovery
is tested separately. Custom fetch adapters without token support are checked
between fetches only. No cancellation latency claim for arbitrary networks.
