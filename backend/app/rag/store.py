"""Chunk persistence and database-side retrieval (spec 7.4, 10.2, 10.4).

- `sync_chunks()` writes a project's document and decision-record chunks to the `chunks` table (page, lines,
  bbox, section_path, token_count, text_hash, metadata filters). Rows are keyed deterministically, so a rebuild
  only inserts what is new and deletes what disappeared.
- Embedding cache by chunk text hash: for stable embedders (bge-m3, hashing) a vector already stored for the
  same text and model is reused instead of re-encoded.
- On PostgreSQL, `dense_sql()` / `sparse_sql()` run the HNSW cosine search (`embedding <=> :q`) and the
  `websearch_to_tsquery` + `ts_rank_cd` keyword search on the generated `tsv` column, within scope filters."""
from __future__ import annotations

import hashlib
import json

import numpy as np
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.models import ChunkRow
from app.rag.chunking import Chunk

FILTER_KEYS = ("package_id", "item_id", "vendor", "kind", "agent", "document_id", "subject")


def text_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def row_id(project_id: str, chunk_id: str) -> str:
    return hashlib.md5(f"{project_id}:{chunk_id}".encode()).hexdigest()


def _meta(c: Chunk) -> dict:
    m = {k: c.meta.get(k) for k in FILTER_KEYS if c.meta.get(k) is not None}
    m |= {k: c.meta[k] for k in ("filename", "run_id", "sentence", "table") if k in c.meta}
    m["chunk_id"] = c.id
    return m


def cached_embeddings(db: Session, hashes: list[str], model: str) -> dict[str, list[float]]:
    if not hashes:
        return {}
    out: dict[str, list[float]] = {}
    for i in range(0, len(hashes), 500):
        part = hashes[i:i + 500]
        for h, e in db.execute(select(ChunkRow.text_hash, ChunkRow.embedding).where(
                ChunkRow.text_hash.in_(part), ChunkRow.embedding_model == model, ChunkRow.embedding.is_not(None))):
            out.setdefault(h, e)
    return out


def embed_with_cache(db: Session | None, embedder, texts: list[str]) -> tuple[np.ndarray, int]:
    """Vectors for `texts`; for stable embedders, reuse stored vectors by text hash. Returns (matrix, reused)."""
    if not getattr(embedder, "stable", False) or db is None:
        return embedder.fit(texts), 0
    hs = [text_hash(t) for t in texts]
    have = cached_embeddings(db, list(dict.fromkeys(hs)), embedder.name)
    missing = [i for i, h in enumerate(hs) if h not in have]
    vecs: list = [have.get(h) for h in hs]
    if missing:
        new = embedder.encode([texts[i] for i in missing])
        for j, i in enumerate(missing):
            vecs[i] = new[j]
    return np.asarray(vecs, dtype=np.float32), len(texts) - len(missing)


def sync_chunks(db: Session, project_id: str, chunks: list[Chunk], embeddings: np.ndarray | None, embedder_name: str | None,
                persist_vectors: bool) -> dict:
    """Upsert the project's chunk rows; returns counts. Suspicious lines never reach here (chunk_document drops them)."""
    want = {row_id(project_id, c.id): (i, c) for i, c in enumerate(chunks)}
    existing = {rid: th for rid, th in db.execute(select(ChunkRow.id, ChunkRow.text_hash).where(ChunkRow.project_id == project_id))}
    stale = [rid for rid in existing if rid not in want]
    if stale:
        for i in range(0, len(stale), 500):
            db.execute(delete(ChunkRow).where(ChunkRow.id.in_(stale[i:i + 500])))
    added = updated = 0
    for rid, (i, c) in want.items():
        th = text_hash(c.text)
        vec = [float(x) for x in embeddings[i]] if (persist_vectors and embeddings is not None) else None
        if rid in existing:
            if existing[rid] == th:
                continue
            row = db.get(ChunkRow, rid)
            updated += 1
        else:
            row = ChunkRow(id=rid, project_id=project_id)
            db.add(row)
            added += 1
        row.document_id = c.meta.get("document_id") if c.kind == "document" else None
        row.run_id = c.meta.get("run_id")
        row.kind, row.text, row.text_hash = c.kind, c.text, th
        row.page, row.line_start, row.line_end = c.meta.get("page"), c.meta.get("line_start"), c.meta.get("line_end")
        row.bbox, row.section_path = c.meta.get("bbox"), c.meta.get("section_path")
        row.token_count = len(c.text.split())
        row.meta = json.loads(json.dumps(_meta(c), default=str))
        row.embedding = vec
        row.embedding_model = embedder_name if vec is not None else None
    db.flush()
    return {"added": added, "updated": updated, "deleted": len(stale), "total": len(want)}


# ------------------------------------------------------------------ PostgreSQL retrieval
def _scope_sql(scope: dict | None, params: dict) -> str:
    clauses = []
    for n, (k, vals) in enumerate((scope or {}).items()):
        if k not in FILTER_KEYS:
            continue
        vals = list(vals) if isinstance(vals, (list, tuple, set)) else [vals]
        names = []
        for m, v in enumerate(vals):
            p = f"f{n}_{m}"
            params[p] = v
            names.append(f":{p}")
        clauses.append(f"(meta->>'{k}') IN ({', '.join(names)})")
    return "".join(f" AND {c}" for c in clauses)


def dense_sql(project_id: str, qvec, k: int, scope: dict | None = None) -> tuple[str, dict]:
    params = {"pid": project_id, "q": "[" + ",".join(f"{float(x):.6f}" for x in qvec) + "]", "k": int(k)}
    sql = ("SELECT id, 1 - (embedding <=> CAST(:q AS vector)) AS score FROM chunks "
           "WHERE project_id = :pid AND embedding IS NOT NULL" + _scope_sql(scope, params) +
           " ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k")
    return sql, params


def sparse_sql(project_id: str, query: str, k: int, scope: dict | None = None) -> tuple[str, dict]:
    params = {"pid": project_id, "q": query, "k": int(k)}
    sql = ("SELECT id, ts_rank_cd(tsv, websearch_to_tsquery('english', :q)) AS score FROM chunks "
           "WHERE project_id = :pid AND tsv @@ websearch_to_tsquery('english', :q)" + _scope_sql(scope, params) +
           " ORDER BY score DESC LIMIT :k")
    return sql, params


def pg_search(db: Session, sql_params: tuple[str, dict]) -> list[tuple[str, float]]:
    sql, params = sql_params
    return [(r[0], float(r[1])) for r in db.execute(text(sql), params)]
