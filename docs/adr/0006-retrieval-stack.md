# 0006 Retrieval: pgvector + tsvector on Postgres, in-memory hybrid on SQLite, optional bge-m3

**Context.** Spec section 10 asks for hybrid retrieval: BM25 plus dense embeddings, fused with RRF, reranked with a cross-encoder, and then MMR. The dense side uses bge-m3, stored in pgvector. Two limits applied. Tests and the demo run on SQLite with no network. Company documents must not go to an unapproved embedding API (org AI-use policy).

**Decision.**
- **Chunks.** Chunks are persisted in a `chunks` table (`app/rag/store.py`). Each row keeps the page, the line range, the bbox and the section path. Rows are keyed deterministically, so a rebuild only writes the differences.
- **PostgreSQL.**
  - Dense search uses `embedding vector(1024)` with an HNSW index (m=16, ef_construction=64) and cosine distance.
  - Keyword search uses a generated `tsv` column with a GIN index, queried with `websearch_to_tsquery` + `ts_rank_cd`.
  - The migration creates both. Alembic autogenerate ignores them (`migrations/env.py`).
- **SQLite and in-memory.**
  - Dense search: in-process vectors.
  - Keyword search: BM25.
  - A character n-gram channel also runs.
- **Ranking.** Both paths use the same ranking steps:
  1. RRF (k = 60).
  2. A cross-encoder reranker: bge-reranker-v2-m3 when available, otherwise a lexical reranker.
  3. MMR (λ = 0.7).
- **Embedders** (`EMBEDDING_PROVIDER`):
  - `local`: bge-m3 via sentence-transformers, loaded only if the weights are already on disk or `EMBEDDING_AUTO_DOWNLOAD=true`.
  - `lsa`: fitted on the project's own chunks; the fallback, with no download.
  - `hashing`: stable, with no download.
  - `openai` and `voyage` are deliberately not wired. They fall back to LSA with a notice until a provider is approved.
- **Embedding cache.** Stable embedders' vectors are cached by chunk text hash.

**Consequences.**
- **No network needed.** The default install needs no download and no network. Retrieval quality then depends on LSA plus BM25.
- **Measured on the fallback.** The figures were measured with the fallback embedder, not bge-m3: traps 20/20, held-out 28/30.
- **Postgres not tested.** The pgvector and tsvector SQL paths have not been run against a real PostgreSQL here.
- **bge-m3 is optional.** It needs the `embeddings` extra and about 4.6 GB of weights, model plus reranker (`WITH_EMBEDDINGS=1` in the Docker build).
