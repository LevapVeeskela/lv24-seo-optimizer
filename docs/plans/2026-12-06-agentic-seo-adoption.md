# Agentic SEO: source review and native integration

Reference: https://github.com/dalroot/agentic-seo/tree/076298081f5d922add5ca96eb87dd1f733072c2a
MIT license, copyright 2026 dalroot. Checkout stored outside engine in sibling ideas/agentic-seo.
No upstream installer, dependency or daemon executed; original implementation.

| Capability | LV24 disposition |
|---|---|
| Technical crawl, schema, CWV, GSC, indexing | Reuse existing engine. |
| AI crawler policy and llms.txt | First native slice via Fetcher and CLI envelope. |
| Answer blocks, citation readiness, E-E-A-T | Partial: native `geo content` for explicit HTML structure, citation and author declarations; question punctuation in EN/RU/ZH; no speculative scores. Claim/source verification and entity provenance remain candidates. |
| Image inventory and loading hints | Partial implementation: missing vs decorative alt and explicit lazy/high-priority conflict; source-only `geo images` adds declared dimensions, URL suffix/MIME format hints and responsive attribute presence from local HTML. Actual dimensions, decoded formats and asset weight remain candidates. |
| Schema diff / rich-result guard | Partial: `geo schema-regression` compares literal supported JSON-LD declarations and existing LV24 field-check counts; unknown on malformed evidence. Current provider eligibility, semantic context expansion, Microdata/RDFa remain separate. |
| Decay, clusters, competitor gaps, orphan pages | Partial: `report content-decay` compares immutable matched page-only GSC collections; verified identity, equal adjacent windows and explicit provider-limited coverage. Follow-up: source-only `report collections` adds bounded metadata candidate discovery; desktop selection and a published engine contract remain pending. Explicit editorial cluster link audit (`geo clusters`) distinguishes observed/missing/unknown edges; `geo topics` provides deterministic lexical candidate groups and exact observed competitor heading gaps from supplied inventories. Native crawl observations are opt-in via `crawl --observations --json`. Source-only `geo orphans` consumes the fingerprint-checked native export, distinguishes positive reachability from unknown negatives, and reports orphan/disconnected candidates only within closed non-truncated exports. Opt-in supplied-embedding complete-link grouping uses a version 2 manifest; explicit CLI-only local encoding is bounded and loopback-only; real-world model evaluation and SERP/provider gap evidence remain planned. |
| CI/GitOps, action plan, HTML/JSON | First offline slice: `geo regression` compares fixed single-page crawl-rule counts on two local HTML snapshots; distinct regression/unknown exit codes. Source-only SARIF/JUnit stdout export adds CI reports with preserved exit codes and optional repository artifact URI (no invented lines). Site coverage, live CI ingestion qualification and evidence-linked tasks remain planned. |
| GitHub discoverability | Optional read-only provider, explicit scope and rate limits. |
| Marketing skills / background service | Selective review; no unrestricted autonomous daemon or paid dependency. |

First slice: `lv24-seo geo policy --site https://example.com --json`.
Fixed set of 13 tokens and three paths; optional llms.txt heading, section and link counts.
Respects own crawler policy, same-origin redirects and existing SSRF guards.
Unknown/blocked evidence stays incomplete; --strict returns exit 5.
Not a citation guarantee, actual bot receipt, ranking or content quality score.
No new dependency or database schema.

Image first slice fixes the parser dropping the absent-alt distinction and adds a pure low-severity image-loading-conflict crawl rule. No actual LCP/CLS claim. Second slice: `geo content --file page.html` or `--url https://example.com/article`. Bounded structural evidence and source fingerprint, no text disclosure, strict unknown handling. No schema or provider write changes. The additive read-only MCP tool `seo_evidence_analysis` exposes seven modes with explicit URL, inline evidence, or configured workspace collection IDs. Existing twelve tools and write gates remain unchanged. Remaining adoption slices and Desktop integration must
use the registry, versioned envelopes, generated contracts and the evidence-first roadmap.
