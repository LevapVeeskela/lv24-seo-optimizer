# Labelled lexical and embedding retrieval

Evaluate an explicit local JSON fixture using the same documents,
queries and relevance grades for each method. No new dependency or
persistent index. SQLite FTS5 is required; unavailable builds return
a typed error, not a silently substituted method.

```bash
lv24-seo geo retrieval-benchmark --manifest docs/research/2026-12-07-retrieval-baseline/manifest.json --k 5 --json
```

The version-1 manifest has documents (id, text) and queries
(id, text, group, relevance). Groups: exact, paraphrase, multilingual.
Relevance maps known document IDs to grades 1 or 2; unlisted documents
are treated as grade 0. Every query must have at least one relevant
document. Bounded: 500000 input bytes, 2..48 documents, 1..32 queries,
1600 characters/document, 400/query, K=1..10. IDs are ASCII alphanumeric,
underscore or hyphen, 1..64 characters. Duplicate IDs/JSON keys rejected.

The lexical baseline builds an ephemeral FTS5 corpus using NFKC/casefold
word tokens and Han character bigrams, unicode61 tokenizer with
remove_diacritics 2, OR of quoted generated tokens (never user MATCH
syntax), ascending BM25 and ID tie break. No stemming or translation.
No lexical matches returns an empty ranking, not invented hits.

Optional: explicitly start a trusted local OpenAI-compatible embedding
server and choose a loaded model supporting the existing adapter limits
(2..1024 dimensions). The following uses an illustrative model identifier:

```bash
lv24-seo geo retrieval-benchmark --manifest fixture.json --k 5 --local-embedding-model YOUR_MODEL_ID --local-embedding-port 1234 --json
```

Only loopback 127.0.0.1, no environment proxy or redirects; 8 texts
per batch, at most 10 requests, existing per-response/time bounds and
120-second cooperative deadline (not a hard process kill). The server
receives document and query texts, never IDs/grades. Do not select an
untrusted server; local software may itself forward text. Model identity
is reported but weights/revision are not attested. No cloud or lexical
fallback if explicitly requested embeddings fail. Cosine normalized
with overflow-safe rescaling; score ties resolved by ID.

Recall@K counts retrieved positive labels / all positives. MRR@K is
reciprocal rank of first positive or zero. nDCG@K uses gains 2^grade-1
and log2 discounts with ideal ranking normalization. Macro means give
equal weight to each query. Output includes all query IDs and ranked
document IDs, grouped means, input SHA-256, model/dimensions and delta
nDCG. An omitted embedding run is null, not zero or a loss.
No automatic promotion. Synthetic results are diagnostic, not real
site retrieval quality, ranking, duplicate equivalence or gap proof.

## Opt-in hybrid evaluation

Pass `--hybrid` together with the explicit loopback model to evaluate
equal-weight reciprocal rank fusion (RRF, constant 60) over the complete
bounded candidate rankings, with document-ID tie-breaks. Missing lexical
matches contribute no lexical score. The lexical and embedding top-K
baselines and the default output remain unchanged. No additional embedding
calls, label tuning, model promotion, or persistent hybrid index.

The first frozen-corpus evaluation is recorded in
[hybrid RRF diagnostic](../research/2026-12-10-hybrid-rrf/README.md).
