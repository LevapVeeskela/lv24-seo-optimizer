# Persistent knowledge index (development)

A derived, separate SQLite FTS5 artifact for one explicitly selected typed
crawl evidence graph. This is not a new workspace schema, multi-site
index or vector database. Source data is read-only throughout.

## Preview and create

```bash
lv24-seo report knowledge-index --previous-run 12 --current-run 13 --url https://example.com/a --depth 2 --index knowledge.sqlite3 --strict --json
```

Preview validates the selected graph and returns its SHA-256 without
creating any file. Review the graph and choose a new destination in an
existing trusted directory. Confirm the exact graph fingerprint:

```bash
lv24-seo report knowledge-index --previous-run 12 --current-run 13 --url https://example.com/a --depth 2 --index knowledge.sqlite3 --strict --allow-write --graph-sha256 GRAPH_SHA --json
```

The same commands work in PowerShell. A changed graph invalidates the
confirmation. Strict mode blocks creation from truncated evidence.
A non-strict artifact preserves the graph's incompleteness flag.
The destination and its SQLite sidecars must not exist; the workspace
database and its sidecar paths are forbidden. The graph hash confirms
content, not a destination path or user identity. The caller chooses
the explicit path on each invocation.

Build in a private temporary directory on the destination filesystem,
commit and quick-check the staged database, then publish using a
no-overwrite hard link. Unsupported filesystems fail rather than
falling back to a potentially overwriting copy. Unix file mode 0600;
on Windows choose a directory with appropriately restricted ACLs.
No crash-durability guarantee for directory metadata. Do not edit
or concurrently replace the artifact. Use a new filename to refresh.

## Search

```bash
lv24-seo report knowledge-search --index knowledge.sqlite3 --graph-sha256 GRAPH_SHA --query "noindex canonical" --verify-source --limit 10 --strict --json
```

Supply the graph hash from the trusted preview/creation receipt.
The artifact is opened immutable, query-only, with trusted_schema off.
The canonical snapshot bytes and stored FTS document text are checked.
Use only trusted locally generated SQLite files: this does not authenticate
the file, attest internal FTS postings or defend against arbitrary malicious
database binaries. --verify-source rebuilds the exact selected graph from
the configured workspace and fails if its fingerprint differs. Otherwise
source_state is unverified. A match verifies selected evidence at read time,
not live site state or latest crawl. No writes or external calls.

Fixed indexed fields: node type, URL, rule ID, pairwise/current state and
task kind. FTS5 unicode61 BM25 OR over normalized word tokens and Han
bigrams. Match syntax is generated from quoted tokens, not raw user
expressions. Rank ties use node ID. Each hit returns its typed node and up
to 20 incident edges with provenance. This is lexical retrieval, not
embedding similarity or causal evidence. No raw HTML or task payloads
are stored, but URLs may contain sensitive query parameters.

Bounds: 4 MB canonical snapshot, 32 MB index file, 1024 nodes, 4096 edges,
400 query characters, 20 hits. Existing graph depth/page bounds apply.
Strict exit 5 indicates incomplete source scope or omitted matches/edges.
Unverified source status is reported separately from truncation.
Keep artifact and hash together; independently manage retention and
deletion. No automatic refresh, cleanup, cross-graph joins or model calls.

## Opt-in semantic and hybrid search

```bash
lv24-seo report knowledge-search --index knowledge.sqlite3 --graph-sha256 GRAPH_SHA --query "noindex canonical" --verify-source --local-embedding-model YOUR_MODEL_ID --local-embedding-port 1234 --hybrid --json
```

With a model explicitly selected, search the full verified graph (1–64 nodes)
using cosine similarity of local embeddings, or add `--hybrid` for fixed
equal-weight RRF (constant 60) with lexical ranking. Larger graphs are
refused rather than silently sampled. The default lexical path is unchanged.
The optional source match is checked before any inference. No provider
credentials, cloud fallback, persisted vectors or artifact modifications.

Only node type, rule ID, pairwise/current state, task kind and URL path
are encoded, not URL authority, query parameters, fragment, HTML or task
payloads. URL paths and caller query text can still contain sensitive
information; use only a trusted explicitly selected loopback model.
Model inputs are bounded; returned vectors are validated, dimensions
consistent and nonzero. No attestation of model revision. FTS postings
are still not attested in hybrid mode. The fused rank is experimental,
not proof of relevance, correctness or causality. See
[synthetic functional smoke](../research/2026-12-10-knowledge-semantic/README.md).

## Persistent vector sidecar

Preview offline, then create with explicit consent and exact graph hash:

```bash
lv24-seo report knowledge-vectors --index knowledge.sqlite3 --output vectors.json --graph-sha256 GRAPH_SHA --local-embedding-model YOUR_MODEL_ID --json
lv24-seo report knowledge-vectors --index knowledge.sqlite3 --output vectors.json --graph-sha256 GRAPH_SHA --local-embedding-model YOUR_MODEL_ID --allow-write --json
lv24-seo report knowledge-search --index knowledge.sqlite3 --graph-sha256 GRAPH_SHA --query "noindex canonical" --local-embedding-model YOUR_MODEL_ID --vector-cache vectors.json --vector-sha256 VECTOR_SHA --verify-source --hybrid --json
```

The cache binds canonical normalized vectors to the graph hash, sorted
document identities, encoding text hash and explicit model alias.
Creation never overwrites an existing file; atomic hard-link publication
in a trusted directory, 0600 on Unix, same filesystem requirement.
Preview makes no inference or writes. Search verifies exact cache hash,
canonical bytes, complete document set, finite unit vectors and model
alias before inference. It re-encodes the first document and the query
in one request, rejects a dimension mismatch or probe cosine below
0.99999, and ranks against persisted vectors. The single probe is a
compatibility check, not model revision attestation; a changed model
must use a fresh artifact. No auto-refresh, cross-graph search or ANN.
Keep the cache and trusted digest together; derived vectors are sensitive.
Default 64 nodes, 1024 dimensions and 2 MB artifact cap. Use a fresh destination.

## Multi-graph lexical search

Select 2–8 immutable graph artifacts in the same trusted directory.
Create a manifest beside them:

```json
{"version":1,"graphs":[{"file":"first.sqlite3","graph_sha256":"GRAPH_SHA_1"},{"file":"second.sqlite3","graph_sha256":"GRAPH_SHA_2"}]}
```

Replace the placeholder hashes with actual lowercase SHA-256 values
from each index creation. Compute the exact manifest file hash, then:

```bash
lv24-seo report knowledge-multi-search --manifest manifest.json --manifest-sha256 MANIFEST_SHA --query "noindex canonical" --verify-source --limit 20 --json
```

No implicit discovery, duplicate graphs, traversal or SQLite sidecars.
The command verifies all snapshots and their stored text before building
one transient in-memory FTS5 corpus. BM25 is calculated globally, rather
than comparing scores computed with different per-graph corpora.
Identical node IDs in separate graphs remain separate evidence, identified
by graph digest and node ID. Source verification checks each graph
against the configured DB sequentially, not one simultaneous snapshot.
Bounds: 8 graphs, 4096 total nodes, 64 MB aggregate index bytes, 20 hits.
No persistent multi-graph database, graph-edge merging, or cross-workspace
source mapping. All files remain unchanged.
See [functional smoke](../research/2026-12-10-multi-graph/README.md).

### Explicit larger vector cache

Add `--max-nodes 256` to `report knowledge-vectors` preview and confirmed
build. This supports up to 256 nodes and 1024 dimensions without changing
the canonical v1 JSON artifact format. Byte budget scales in 2 MB steps
per 64 nodes, capped at 8 MB. No partial sampling, automatic enlargement
or on-demand encoding beyond the original 64-node limit. Cached search
accepts the larger verified artifacts with the same exact digest and
live compatibility probe. Build uses batches of eight under the existing
cooperative deadline. See [256-node CUDA diagnostic](../research/2026-12-10-vector-scale/README.md).

### Global semantic and hybrid multi-graph retrieval

Add `--local-embedding-model MODEL --local-embedding-port 1234` to
`report knowledge-multi-search` for global cosine, and `--hybrid` for
fixed equal-weight RRF (k=60) with global BM25. At most 128 nodes total
and 64 per graph in this on-demand mode. All graph snapshots and optional
source matches are validated before inference. No silently sampled graph.
The model sees typed fields and URL paths, not authority, URL query or
fragment; paths and caller query may still be sensitive.
Graph-scoped identity is retained even for duplicate node IDs.
No independent model relevance guarantee.
The default lexical mode is unchanged. See [CUDA smoke](../research/2026-12-10-multi-graph-semantic/README.md).

### Reuse existing graph vector caches

Manifest version 2 requires all entries to have file, graph_sha256,
vector_file and vector_sha256. Place the existing v1 JSON caches
beside their graph files and the manifest; use distinct portable
basenames and exact lowercase hashes. Choose the same explicit model
used to build all caches. No mixed cached/on-demand manifest or
silent fallback. The existing command and hybrid flag are unchanged.

All graph and cache identities, dimensions and normalized vectors
are verified before inference. Cached mode supports 1024 total nodes,
256 per graph, eight graphs and 32 MB aggregate cache bytes.
One compatibility probe per graph and the query are encoded together
in batches of eight (one or two requests). Global exact cosine or
fixed RRF retains graph-scoped identities. This is not ANN, model
revision attestation or cross-workspace source mapping.
See [CUDA comparison](../research/2026-12-10-multi-graph-cache/README.md).

The full 1024-node aggregate bound was exercised in a [CUDA functional diagnostic](../research/2026-12-10-multi-graph-1024/README.md); the result is not a distinct-site or relevance benchmark.

### Experimental ANN candidate ranking

For a version-2 verified vector manifest and explicit local embedding model,
`report knowledge-multi-search --ann-candidates 64` selects by deterministic
sign-sketch Hamming distance, then reranks the shortlist by exact cosine.
The budget must be at least the requested limit and at most 1024. It is
incompatible with hybrid RRF, which needs the complete semantic ranking.
The index is transient and built on each invocation; no disk artifacts
or writes. All graph/cache validations and live compatibility probes
remain mandatory. The default stays exact cosine. Full candidate coverage
is exact. Approximate mode may omit relevant neighbors. See the [synthetic
diagnostic](../research/2026-12-10-sign-sketch-ann/README.md) for negative
one-shot performance results and recall limitations.

### Persistent ANN sketch (opt-in)

```bash
lv24-seo report knowledge-ann-build --manifest manifest.json --manifest-sha256 MANIFEST_SHA --local-embedding-model MODEL --output sketch.json --json
```

Preview is offline and does not write. To create a new artifact, repeat with
`--allow-write --expected-sha256 ARTIFACT_SHA` from the preview. The destination
must be a new regular JSON filename beside the manifest. Then use
`knowledge-multi-search --ann-candidates 64 --ann-index sketch.json --ann-index-sha256 ARTIFACT_SHA`
with the same verified manifest and explicit local model. No overwrite, no
cloud fallback, no hybrid RRF. Keep the trusted preview digest; loading checks
the manifest, model, ordered identities and shape, not recomputed signs.
The actual vectors are still loaded and validated for exact reranking.
See [persistent microbenchmark](../research/2026-12-10-persistent-ann/README.md).

Real Qwen [accepted-answer diagnostic](../research/2026-12-10-real-ann-seo/README.md) shows a relevant answer lost even with half the candidate corpus. Exact remains the default.
