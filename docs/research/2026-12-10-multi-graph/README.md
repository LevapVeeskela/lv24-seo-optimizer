# Federated global BM25 functional smoke

Eight real immutable SQLite graph artifacts from a synthetic source,
84 graph-scoped nodes, 303104 aggregate artifact bytes. Three queries,
three repetitions each, optional source match enabled. Results identical
across repetitions, all source/index/manifest file digests unchanged.
Observed query durations 71--89 ms including all source checks.
18 matches for page, 36 for noindex canonical (20 returned, truncation
explicit), zero for resolution. No network calls.
Small synthetic functional smoke only, not a relevance or maximum-size
benchmark. Reproduce in the candidate checkout with the retained script.
