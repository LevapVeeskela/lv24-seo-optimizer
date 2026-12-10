# Adaptive page acquisition: bounded AIMD

Opt in: crawl --workers 8 --adaptive-workers. Starts with one page per
batch; two full healthy batches (<500ms per result, HTTP 2xx) increase
the limit by one. Any error, 5xx, 429 or result >=1500ms halves it to
at least one. Other outcomes reset the healthy streak without increase.
429 still terminates acquisition; no extra retries. Stateless batch
semantics persist even with one submitted page. Crawl-delay forces
serial fallback. The policy is timing-dependent and not a requests/s
limit or a substitute for authorization and responsible pacing.

Six actual loopback TCP runs (100 pages, 20ms artificial service delay,
three per mode). All 102 requests, 100 nodes, 99 edges, 1000 observations,
600 unique stored issues, full coverage, SQLite integrity OK.
Fixed 8: median .7838 s; adaptive ceiling 8: median 1.3990 s. Adaptive
reached the ceiling with seven increases and no decreases in each run;
actual server peak 5..8, submitted peak 8. Ramp-up overhead is expected.
A separate deterministic test verifies decrease and terminal throttle.
No real-site performance or overload-prevention guarantee.
