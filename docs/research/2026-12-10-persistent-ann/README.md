# Persistent bit-packed sign sketches

Same 1024 clustered synthetic vectors, 1024 dimensions, 24 queries, candidate
budget 64 and top 20 as the earlier transient diagnostic. CPU microbenchmark
includes reading, validating and decoding the persistent artifact, building
the in-memory shortlist object and ranking. Graph/vector-cache validation,
embedding inference and the rest of the CLI are excluded.

| Format | Artifact bytes | Median exact ms | Transient ms | Load + rank ms |
|---|---:|---:|---:|---:|
| Initial byte per coordinate (discarded) | 2112696 | 60.60 | 78.12 | 59.50 |
| Final bit-packed | 277688 | 60.66 | 99.65 | 26.46 |

All 24 queries match the transient shortlist and have recall@20 = 1.0 on
this favorable clustered geometry. Final preview 77.27 ms, create 86.24 ms.
This is not a full CLI speedup or a representative embedding/SEO benchmark.
The initial byte-format result is retained as a negative design diagnostic;
the reproduction script uses the final bit-packed implementation.

The file is sensitive derived data. Only a trusted builder's expected digest
is a valid integrity anchor. Loading verifies schema, exact manifest bytes,
model, dimensions and ordered scoped IDs, but deliberately does not recompute
all signs. A maliciously regenerated digest is not authenticity. The original
graph/vector checks and live probe remain required. Exact cosine is default.
