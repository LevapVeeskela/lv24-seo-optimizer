# Fixed synthetic retrieval diagnostic

24 hand-authored SEO passages and 24 queries, eight each exact,
paraphrase and multilingual. English, Russian, Chinese and German.
Judgments fixed before running: 2 directly relevant, 1 partially relevant,
unlisted = 0 by construction. Labels were authored with the fixture,
not independently assessed; this is a small illustrative diagnostic,
not a representative or blind held-out evaluation.

Use K=5, macro recall, reciprocal rank and graded nDCG at K. FTS5
unicode61 BM25 OR over NFKC/casefold word tokens and Han bigrams,
deterministic ID tie-break, no query expansion. Optional cosine
retrieval on the same raw document/query texts using an explicitly
named loopback encoder. No relevance labels sent to encoder.

Record all query rankings and aggregate by group. No tuning after
inspection. No promotion even if a candidate wins; require an
independent real-world fixture, model revision and reproducible
runtime measurements for any future acceptance decision.
