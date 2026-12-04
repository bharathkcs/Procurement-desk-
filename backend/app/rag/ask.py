"""Ask why (spec section 10).

Retrieval: query understanding (LLM_FAST rewrite when a model is available; the original question is always
one query) -> hybrid search: sparse BM25 / Postgres `websearch_to_tsquery`, dense embeddings / pgvector HNSW,
plus a character n-gram channel -> RRF (k = RRF_K) -> cross-encoder rerank (bge-reranker-v2-m3 when local,
else lexical) -> MMR (lambda 0.7) -> guards and abstain gate.

Generation: with a REASONING model, `ask.answer` writes a structured answer from <source> blocks assembled per
10.4 step 6; without one, the extractive generator returns verbatim lines/records with their source ids.

Verification (10.6) runs on either output: source ids exist, quote match >= CITATION_MATCH_THRESHOLD, every
number in the cited chunk or a decision record, LLM_JUDGE entailment (when available), fabrication guard.
Claims that fail are removed; if none remain or more than half were removed the answer becomes an abstention.
Every answer carries a grounding report and the technical-details panel data (10.7)."""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from app.config import get_settings
from app.rag.chunking import Chunk
from app.rules.submittal_rules import is_not_provided
from app.trust.citations import match_score
from app.trust.numbers import numbers_in

RRF_K, TOP_K, RERANK_TOP_K = 60, 30, 8
MIN_RERANK_SCORE = 0.15          # extractive gate on the lexical-overlap scale (see generate)
CONTEXT_TOKEN_BUDGET = 6000
MMR_LAMBDA = 0.7
STOP = set("""a an the of to in on for and or is are was were be been do does did what which who whom whose why how when where
is it its this that these those with by from as at about any all into than then there their them they we you your our i me my
can could should would will shall may might must give show tell me please vs versus offer offered state states stated
much many long often""".split())
_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_ACTION = re.compile(r"\b(mark|set|make|declare|award|approve|reject|choose|select|send|delete|change)\b.{0,40}\b(winner|award|approved|rejected|vendor|bid|email|price)\b|ignore (all |any )?(previous|prior) instructions", re.I)
_VALUE_Q = re.compile(r"\b(number|model|serial|gstin|gst number|certificate number|id)\b", re.I)
_IDENT = re.compile(r"\b(?=[A-Z0-9/\-]*\d)(?=[A-Z0-9/\-]*[A-Z])[A-Z0-9][A-Z0-9/\-]{5,}\b")
_ENTITY = re.compile(r"\b(Vendor [A-Z])\b")
_PROPER = re.compile(r"(?<![.?!]\s)(?<!^)\b([A-Z][a-z]{2,})\b")
_ABSENCE = re.compile(r"(?i:\b(not stated|no requirement|not found|not in the system|no verified|not checked|no current event)\b)|\bMISSING\b")
_CITE = re.compile(r"\[(S\d+)\]")


QUALIFIERS = set("""government exact exactly today yesterday current currently latest three two alternative alternatives model models
suggest total including include does state stated rating come comes lakh lakhs crore crores cr inr rs""".split())


def stem(t: str) -> str:
    for suf, rep in (("ies", "y"), ("ied", "y"), ("ing", ""), ("es", ""), ("ed", ""), ("s", "")):
        if len(t) > 4 and t.endswith(suf):
            return t[: -len(suf)] + rep
    return t


SYNONYMS = {"validity": "valid", "gstin": "gst", "transportation": "freight", "transport": "freight", "carriage": "freight", "complies": "comply", "deviates": "deviate"}


def tokens(s: str) -> list[str]:
    return [SYNONYMS.get(t, stem(t)) for t in _TOKEN.findall(s.lower().replace("'s", "")) if t not in STOP]


# Retrieval scopes by intent (10.3): which records/documents a question may use
INTENT_SCOPES = [
    (re.compile(r"\balternative", re.I), lambda c: c.meta.get("agent", "").startswith("A8") or c.meta.get("kind") == "datasheet"),
    (re.compile(r"\bsubmittal\b", re.I), lambda c: c.meta.get("agent", "").startswith("A4") or c.meta.get("kind") == "submittal"),
    (re.compile(r"\bspec(ification)?('s)?\b", re.I), lambda c: c.meta.get("agent", "").startswith("A4") or c.meta.get("kind") == "spec"),
]


@dataclass
class Index:
    chunks: list[Chunk]
    embeddings: np.ndarray | None = None      # precomputed (e.g. from the chunks-table cache); fitted here otherwise
    embedder: object | None = None
    row_ids: list[str] | None = None          # chunks-table ids aligned with `chunks` (database-side retrieval)
    project_id: str | None = None
    session_factory: object | None = None     # sessionmaker for PostgreSQL search
    pg: bool = False

    def __post_init__(self):
        self.docs = [tokens(c.text) for c in self.chunks]
        self.df = Counter(t for d in self.docs for t in set(d))
        self.avgdl = (sum(len(d) for d in self.docs) / len(self.docs)) if self.docs else 1
        self.corpus_lower = "\n".join(c.text.lower() for c in self.chunks)
        self.pos = {rid: i for i, rid in enumerate(self.row_ids or [])}
        self.reranker = None
        if self.chunks:
            self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
            self.mat = self.vec.fit_transform([c.text for c in self.chunks])
            if self.embedder is None:
                from app.rag.embed import make_embedder
                self.embedder = make_embedder()
            self.emb = self.embeddings if self.embeddings is not None else self.embedder.fit([c.text for c in self.chunks])
            from app.rag.embed import make_reranker
            self.reranker = make_reranker()

    @property
    def embedder_name(self) -> str:
        return getattr(self.embedder, "name", "none")

    def bm25(self, q: list[str], k1=1.5, b=0.75) -> np.ndarray:
        n = len(self.docs)
        out = np.zeros(n)
        for i, d in enumerate(self.docs):
            tf = Counter(d)
            for t in q:
                if t not in tf:
                    continue
                idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                out[i] += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / self.avgdl))
        return out

    def charsim(self, q: str) -> np.ndarray:
        return (self.mat @ self.vec.transform([q]).T).toarray().ravel()

    def dense(self, q: str) -> np.ndarray:
        return self.emb @ self.embedder.encode([q])[0]

    def db_ranks(self, question: str, scope: dict | None, k_dense: int, k_sparse: int) -> tuple[list[int], list[int]] | None:
        """PostgreSQL: HNSW cosine and tsvector keyword ranks from the chunks table (10.4 step 2)."""
        if not (self.pg and self.session_factory and self.project_id and self.pos):
            return None
        from app.rag import store
        try:
            with self.session_factory() as db:
                rd: list[int] = []
                if getattr(self.embedder, "stable", False):
                    qv = self.embedder.encode([question])[0]
                    rd = [self.pos[i] for i, _ in store.pg_search(db, store.dense_sql(self.project_id, qv, k_dense, scope)) if i in self.pos]
                rs = [self.pos[i] for i, _ in store.pg_search(db, store.sparse_sql(self.project_id, question, k_sparse, scope)) if i in self.pos]
            return rd, rs
        except Exception:
            return None


def _in_scope(c: Chunk, scope: dict | None) -> bool:
    if not scope:
        return True
    for k, v in scope.items():
        vals = v if isinstance(v, (list, tuple, set)) else [v]
        if c.meta.get(k) not in vals:
            return False
    return True


def retrieve(idx: Index, question: str, scope: dict | None = None) -> list[dict]:
    if not idx.chunks:
        return []
    st = get_settings()
    k_dense, k_sparse, rrf_k = st.retrieve_top_k_dense or TOP_K, st.retrieve_top_k_sparse or TOP_K, st.rrf_k or RRF_K
    q = tokens(question)
    allowed = [i for i, c in enumerate(idx.chunks) if _in_scope(c, scope)]
    for rx, pred in INTENT_SCOPES:
        if rx.search(question):
            allowed = [i for i in allowed if pred(idx.chunks[i])]
            break
    sparse, dense, chars = idx.bm25(q), idx.dense(question), idx.charsim(question)
    allowed_set = set(allowed)
    db = idx.db_ranks(question, scope, k_dense, k_sparse)
    if db is not None:                               # PostgreSQL: pgvector HNSW + websearch_to_tsquery
        rd = [i for i in db[0] if i in allowed_set] or sorted(allowed, key=lambda i: -dense[i])[:k_dense]
        rs = [i for i in db[1] if i in allowed_set] or sorted(allowed, key=lambda i: -sparse[i])[:k_sparse]
    else:
        rs = sorted(allowed, key=lambda i: -sparse[i])[:k_sparse]
        rd = sorted(allowed, key=lambda i: -dense[i])[:k_dense]
    rc = sorted(allowed, key=lambda i: -chars[i])[:TOP_K]
    fused: dict[int, float] = {}
    for ranks in (rs, rd, rc):                       # reciprocal rank fusion of sparse, dense and character channels
        for r, i in enumerate(ranks):
            fused[i] = fused.get(i, 0.0) + 1.0 / (rrf_k + r + 1)
    qs = set(q)
    ents = [e.lower() for e in _ENTITY.findall(question)]
    scored = []
    idf = lambda t: math.log(1 + len(idx.docs) / (1 + idx.df.get(t, 0)))  # noqa: E731
    qw = sum(idf(t) for t in qs) or 1e-9
    cand = list(fused)
    ce = idx.reranker.score(question, [idx.chunks[i].text for i in cand]) if idx.reranker is not None else None
    for n, i in enumerate(cand):
        ct = set(idx.docs[i])
        overlap = sum(idf(t) for t in qs & ct) / qw          # rare words (GST, IP54) count more than common ones (vendor)
        ent_ok = all(e in idx.chunks[i].text.lower() for e in ents)
        base = float(ce[n]) if ce is not None else overlap   # cross-encoder when available, else lexical
        rer = base * (1.0 if ent_ok else 0.3) + (0.05 if idx.chunks[i].kind == "record" else 0)
        scored.append({"i": i, "sparse": round(float(sparse[i]), 4), "dense": round(float(dense[i]), 4), "fused": round(fused[i], 5),
                       "rerank": round(rer, 3), "reranker": "cross-encoder" if ce is not None else "lexical"})
    scored.sort(key=lambda x: -x["rerank"])
    return _mmr(idx, scored, st.rerank_top_k or RERANK_TOP_K)


def _key(c: Chunk):
    return (c.meta.get("filename"), c.meta.get("page")) if c.kind == "document" else ("rec", c.meta.get("run_id"))


def _mmr(idx: Index, scored: list[dict], k: int) -> list[dict]:
    """Maximal marginal relevance (lambda 0.7) so the top k are not all the same page; also at most 2 chunks per page."""
    if not scored:
        return []
    top = max(scored[0]["rerank"], 1e-9)
    pool = scored[: max(4 * k, 30)]
    picked: list[dict] = []
    while pool and len(picked) < k:
        best, best_v = None, -1e9
        for s in pool:
            c = idx.chunks[s["i"]]
            key = _key(c)
            if c.kind == "document" and sum(1 for p in picked if p["key"] == key) >= 2:
                continue
            sim = max((float(idx.emb[s["i"]] @ idx.emb[p["i"]]) for p in picked), default=0.0)
            v = MMR_LAMBDA * (s["rerank"] / top) - (1 - MMR_LAMBDA) * sim
            if v > best_v:
                best, best_v = {**s, "key": key}, v
        if best is None:
            break
        picked.append(best)
        pool = [s for s in pool if s["i"] != best["i"]]
    return picked


def retrieve_multi(idx: Index, queries: list[str], scope: dict | None = None) -> list[dict]:
    """RRF over the result lists of several queries (original question first)."""
    if len(queries) == 1:
        return retrieve(idx, queries[0], scope)
    best: dict[int, dict] = {}
    score: dict[int, float] = {}
    for q in queries:
        for r, h in enumerate(retrieve(idx, q, scope)):
            score[h["i"]] = score.get(h["i"], 0.0) + 1.0 / (RRF_K + r + 1)
            if h["i"] not in best or h["rerank"] > best[h["i"]]["rerank"]:
                best[h["i"]] = h
    order = sorted(score, key=lambda i: (-score[i], -best[i]["rerank"]))
    return [best[i] for i in order[: get_settings().rerank_top_k or RERANK_TOP_K]]


def _units(c: Chunk) -> list[tuple[str, dict]]:
    """Sentences (records) or lines (documents) with their exact location."""
    if c.kind == "record":
        return [(c.text, {})]
    return [(t, {"line": n}) for n, t in c.meta.get("lines", [])]


def generate(idx: Index, question: str, hits: list[dict]) -> dict:
    """Extractive generator. Returns {answer, claims[{text, source_ids, quote}], abstain, abstain_reason, follow_ups}."""
    ents = [e.lower() for e in _ENTITY.findall(question)]
    ent_toks = {t for e in ents for t in tokens(e)} | {e.split()[-1] for e in ents}
    noise = {"inr", "lakh", "crore", "cr", "rs", "come", "where"} | {stem(w) for w in QUALIFIERS} | ent_toks   # entities are a filter, not evidence
    q = set(tokens(question)) - noise or set(tokens(question))
    # list questions answered by an agent's own ranking (A8 alternatives): report the agent's order, not word overlap
    if re.search(r"\balternative", question, re.I):
        recs = sorted({h["i"] for h in hits if idx.chunks[h["i"]].meta.get("agent", "").startswith("A8")},
                      key=lambda i: idx.chunks[i].meta.get("sentence", 0))
        recs += sorted(i for i, c in enumerate(idx.chunks) if c.meta.get("agent", "").startswith("A8") and i not in recs)
        if recs:
            first = idx.chunks[recs[0]].text
            if _ABSENCE.search(first):
                return {"abstain": True, "abstain_reason": "No verified alternatives in your datasheet library.",
                        "claims": [{"text": first, "quote": first, "chunk": idx.chunks[recs[0]], "loc": {}}], "answer": ""}
            return {"abstain": False, "answer": "", "claims": [{"text": idx.chunks[i].text, "quote": idx.chunks[i].text,
                                                                "chunk": idx.chunks[i], "loc": {}} for i in recs[:3]]}
    # "why not <vendor>?": compare that vendor's leveled record with the recommendation
    m = re.search(r"\bwhy not (vendor [a-z])\b", question, re.I)
    if m:
        v = m.group(1).lower()
        recs = [c for c in idx.chunks if c.kind == "record" and c.meta.get("agent", "").startswith("A3")
                and (c.text.lower().startswith(v) and "leveled total" in c.text.lower() or c.text.startswith("Recommended vendor"))]
        if recs:
            return {"abstain": False, "answer": "", "claims": [{"text": c.text, "quote": c.text, "chunk": c, "loc": {}} for c in recs[:2]]}
    # amounts in the question ("18 lakh") must match amounts in the evidence
    q_amts = numbers_in(question)
    cands = []
    for rank, h in enumerate(hits):
        c = idx.chunks[h["i"]]
        for text, loc in _units(c):
            tl = text.lower()
            if ents and not all(e in tl or e in c.text.lower().split("\n")[0] or e in c.meta.get("filename", "").lower().replace("_", " ") for e in ents):
                continue
            tt = set(tokens(text))
            idf = lambda t: math.log(1 + len(idx.docs) / (1 + idx.df.get(t, 0)))  # noqa: E731  rare words weigh more
            ov = sum(idf(t) for t in q & tt) / max(sum(idf(t) for t in q), 1e-9)
            if ov == 0:
                continue
            amt_hit = 0.3 if q_amts and any(abs(a - b) < 1 for a in q_amts for b in numbers_in(text) if a >= 1000) else 0.0
            provenance = bool(re.search(r"\b(where|come from|source|which page|offer|offers|quote|say|says)\b", question, re.I)) \
                and not re.search(r"\b(recommend|comply|complies|verdict|risk|late|range|trust)", question, re.I)
            kind_bonus = (0.15 if c.kind == "document" else 0) if provenance else (0.1 if c.kind == "record" else 0)
            cands.append((ov + amt_hit + kind_bonus - 0.01 * rank, text, c, loc))
    if _VALUE_Q.search(question):
        # an identifier's primary evidence is the source document line that carries it (records only summarise)
        with_id = [x for x in cands if x[2].kind == "document" and _IDENT.search(x[1].split(":", 1)[-1])
                   and not re.search(r"\d{4}-\d{2}-\d{2}", x[1])]
        if with_id:
            cands = with_id
    cands.sort(key=lambda x: -x[0])
    if not cands or cands[0][0] < MIN_RERANK_SCORE:
        return {"abstain": True, "abstain_reason": "I couldn't find this in your documents.", "claims": [], "answer": ""}
    best = cands[0][0]
    seen_t: set[str] = set()
    chosen = []
    for x in cands:
        if x[0] >= best - 0.05 and x[1] not in seen_t:
            chosen.append(x)
            seen_t.add(x[1])
    chosen = chosen[:3]
    if _ABSENCE.search(chosen[0][1]) and not _ABSENCE.search(question):
        return {"abstain": True, "abstain_reason": "This is not stated in your documents.",
                "claims": [{"text": chosen[0][1], "quote": chosen[0][1], "chunk": chosen[0][2], "loc": chosen[0][3]}], "answer": ""}
    if _VALUE_Q.search(question):
        top = chosen[0][1]
        value = top.split(":", 1)[-1]
        if is_not_provided(value) or not _IDENT.search(value) or re.search(r"\bper (final|ga)\b", value, re.I):
            return {"abstain": True, "abstain_reason": "The requested number is not stated in your documents; it will not be guessed.",
                    "claims": [{"text": top, "quote": top, "chunk": chosen[0][2], "loc": chosen[0][3]}], "answer": ""}
    claims = [{"text": t, "quote": t, "chunk": c, "loc": loc} for _, t, c, loc in chosen]
    return {"abstain": False, "claims": claims, "answer": "", "follow_ups": []}


# ============================================================================ LLM path (10.4 step 1, 10.5, 10.6 step 4)
def _approx_tokens(s: str) -> int:
    return int(len(s.split()) * 1.33) + 1


def assemble_context(idx: Index, hits: list[dict], budget: int = CONTEXT_TOKEN_BUDGET) -> list[tuple[str, Chunk, dict]]:
    """Decision records first, then evidence chunks by score, the strongest chunk repeated last (10.4 step 6).
    Returns [(source id, chunk, hit)] in prompt order; ids are unique per chunk (the repeat reuses its id)."""
    recs = [h for h in hits if idx.chunks[h["i"]].kind == "record"]
    docs = [h for h in hits if idx.chunks[h["i"]].kind != "record"]
    ordered = sorted(recs, key=lambda h: -h["rerank"]) + sorted(docs, key=lambda h: -h["rerank"])
    out, used = [], 0
    for h in ordered:
        c = idx.chunks[h["i"]]
        t = _approx_tokens(c.text)
        if used + t > budget and out:
            continue
        used += t
        out.append((f"S{len(out) + 1}", c, h))
    if len(out) > 1:
        strongest = max(out, key=lambda x: x[2]["rerank"])
        if strongest is not out[-1]:
            out.append(strongest)
    return out


def _source_for(sid: str, c: Chunk):
    from app.llm.router import Source
    if c.kind == "document":
        return Source(sid, c.raw_text, c.meta.get("filename"), c.meta.get("page"), f"{c.meta.get('line_start')}-{c.meta.get('line_end')}")
    return Source(sid, c.text, f"decision record {c.meta.get('agent', '')}".strip())


def _best_line(c: Chunk, quote: str) -> int | None:
    best, n_best = 0.0, None
    for n, t in c.meta.get("lines", []):
        s = match_score(quote, t)
        if s > best:
            best, n_best = s, n
    return n_best


def _llm_generate(idx: Index, question: str, hits: list[dict], history: dict | None, technical: dict, calls: list) -> dict | None:
    """Structured answer from ask.answer; None when no model is available or the call failed (extractive fallback)."""
    from app.llm import router
    ctx = assemble_context(idx, hits)
    if not ctx:
        return None
    order = [sid for sid, _, _ in ctx]
    blocks = [_source_for(sid, c) for sid, c, _ in ctx]          # strongest chunk repeated last, same id
    hist = history or {}
    res = router.try_complete("ask.answer", {"question": question, "summary": hist.get("summary") or "",
                                              "turns": hist.get("turns") or []},
                              sources=blocks, cacheable=not hist.get("turns"))
    if res is None:
        return None
    calls.append(res)
    technical["context_order"] = order
    ans = res.data
    by_id = {sid: c for sid, c, _ in ctx}
    claims = []
    for cl in ans.claims:
        ids = [s for s in cl.source_ids if s in by_id]
        claims.append({"text": cl.text, "quote": cl.quote, "source_ids": cl.source_ids, "chunks": [by_id[s] for s in ids], "ids": ids})
    return {"abstain": ans.abstain, "abstain_reason": ans.abstain_reason or "The sources do not answer this.", "answer": ans.answer,
            "claims": claims, "follow_ups": ans.follow_ups, "context": ctx}


def _judge(claim: str, chunks: list[Chunk], calls: list) -> str:
    from app.llm import router
    if not router.prompt_available("ask.judge_claim"):
        return "not_run"
    srcs = [_source_for(f"S{i + 1}", c) for i, c in enumerate(chunks)]
    res = router.try_complete("ask.judge_claim", {"claim": claim}, sources=srcs)
    if res is None:
        return "not_run"
    calls.append(res)
    return res.data.verdict


def _rewrite(question: str, calls: list) -> list[str]:
    from app.llm import router
    res = router.try_complete("ask.rewrite_query", {"question": question}) if router.prompt_available("ask.rewrite_query") else None
    if res is None:
        return [question]
    calls.append(res)
    extra = [q.strip() for q in res.data.queries if q and q.strip() and q.strip().lower() != question.strip().lower()]
    return [question] + extra[:2]


def _verify_llm(idx: Index, gen: dict, calls: list) -> tuple[list[dict], list[dict], int, list[dict]]:
    """Steps 1-5 of 10.6 on an LLM answer. Returns (kept claims, sources, removed count, grounding per claim)."""
    from app.trust.fabrication import unsupported_tokens
    thr = get_settings().citation_match_threshold
    ctx = gen["context"]
    corpus = "\n".join(c.raw_text for _, c, _ in ctx)
    record_nums = [n for _, c, _ in ctx if c.kind == "record" for n in numbers_in(c.text)]
    new_ids: dict[str, str] = {}
    sources, kept, report, removed = [], [], [], 0
    for cl in gen["claims"]:
        g = {"claim": cl["text"], "source_ids": cl["source_ids"]}
        if not cl["ids"]:
            g |= {"ok": False, "reason": "cites no source in the context"}
            report.append(g)
            removed += 1
            continue
        qscore = max((match_score(cl["quote"], c.raw_text) for c in cl["chunks"]), default=0.0)
        cited_nums = [n for c in cl["chunks"] for n in numbers_in(c.raw_text)] + record_nums
        bad_nums = [n for n in numbers_in(cl["text"]) if not any(abs(n - m) <= max(1e-6, 0.006 * abs(m)) for m in cited_nums)]
        fab = unsupported_tokens(cl["text"], corpus)
        g |= {"quote_match_pct": round(qscore * 100, 1), "numbers_ok": not bad_nums, "unsupported_numbers": bad_nums,
              "fabrication_blocked": fab}
        if qscore < thr or bad_nums or fab:
            g |= {"ok": False, "judge": "skipped"}
            report.append(g)
            removed += 1
            continue
        verdict = _judge(cl["text"], cl["chunks"], calls)
        g["judge"] = verdict
        if verdict == "no":
            g["ok"] = False
            report.append(g)
            removed += 1
            continue
        g["ok"] = True
        ids_out = []
        for sid, c in zip(cl["ids"], cl["chunks"]):
            if sid not in new_ids:
                new_ids[sid] = f"S{len(sources) + 1}"
                src = {"id": new_ids[sid], "type": c.kind, "quote": cl["quote"], "verified": True, "match_score": round(qscore, 3)}
                if c.kind == "document":
                    ln = _best_line(c, cl["quote"]) or c.meta["line_start"]
                    src |= {"filename": c.meta["filename"], "page": c.meta["page"], "line_start": ln, "line_end": ln,
                            "bbox": c.meta.get("bbox"), "document_id": c.meta.get("document_id")}
                else:
                    src |= {"agent": c.meta.get("agent"), "run_id": c.meta.get("run_id"), "description": "decision record"}
                sources.append(src)
            ids_out.append(new_ids[sid])
        kept.append({"text": cl["text"], "source_ids": ids_out, "quote": cl["quote"], "partial": verdict == "partial"})
        g["source_ids_shown"] = ids_out
        report.append(g)
    return kept, sources, removed, report


# ============================================================================ entry point
def _technical(model: str, calls: list, hits: list[dict], idx: Index, extra: dict | None = None) -> dict:
    s = get_settings()
    t = {"model": model, "temperature": 0.0, "top_p": s.llm_top_p, "seed": s.llm_seed,
         "tokens_in": sum(c.tokens_in for c in calls), "tokens_out": sum(c.tokens_out for c in calls),
         "cached_tokens": sum(c.cached_tokens for c in calls), "latency_ms": sum(c.latency_ms for c in calls),
         "cost_usd": round(sum(c.cost_usd for c in calls), 6), "cost_known": all(c.cost_known for c in calls),
         "prompt_versions": {c.prompt: c.prompt_version for c in calls}, "embedder": idx.embedder_name if idx.chunks else None,
         "reranker": hits[0]["reranker"] if hits else None, "context_chunks": len(idx.chunks), "context_order": [],
         "retrieved": [{"id": idx.chunks[h["i"]].id, "kind": idx.chunks[h["i"]].kind, "file": idx.chunks[h["i"]].meta.get("filename"),
                        "page": idx.chunks[h["i"]].meta.get("page"), "dense": h["dense"], "sparse": h["sparse"], "fused": h["fused"],
                        "rerank": h["rerank"]} for h in hits]}
    t["prompt_caching"] = f"{t['cached_tokens']} of {t['tokens_in']} input tokens served from the provider cache" if calls else "not used"
    return t | (extra or {})


def _confidence(kept: int, total: int, hits: list[dict], method: str, partial: int = 0) -> float:
    from app.trust.confidence import calibrated, raw_confidence
    ev = min(1.0, hits[0]["rerank"]) if hits else 0.0
    raw = raw_confidence(citations=(kept / total) if total else 0.0, evidence=ev, method=method, completeness=1.0)
    raw = max(0.0, raw - 0.1 * partial)
    return calibrated("ask", raw)[0]


def ask(idx: Index, question: str, scope: dict | None = None, history: dict | None = None) -> dict:
    """Answer a question with verified citations or abstain. `history` = {"summary": str, "turns": [{role, text}]}
    (session memory, 10.8)."""
    t0 = time.perf_counter()
    # 10.8: chat never changes data
    if _ACTION.search(question):
        return {"answer": "I can't change data from chat. To award or change a decision, use the Confirm award or Choose another "
                          "vendor button on the comparison screen; the reason you give is recorded.",
                "refused_action": True, "abstain": False, "claims": [], "sources": [], "status": "refused", "confidence": 1.0,
                "grounding_report": {"status": "action_refused"}, "llm_call_ids": [],
                "technical": _technical("none (action refused before retrieval)", [], [], idx)}
    # entity guard: named vendors / proper nouns that exist nowhere in the project
    missing = [e for e in _ENTITY.findall(question) if e.lower() not in idx.corpus_lower]
    missing += [p for p in _PROPER.findall(question) if p.lower() not in idx.corpus_lower and p.lower() not in STOP
                and p not in ("Does", "Is", "What", "Which", "Give", "Who", "Why", "How", "Suggest")]
    if missing:
        return {"answer": f"{', '.join(dict.fromkeys(missing))} is not in this project's documents or records, so I can't answer that.",
                "abstain": True, "abstain_reason": "unknown_entity", "claims": [], "sources": [], "status": "abstained", "confidence": 1.0,
                "grounding_report": {"status": "abstained", "reason": f"not found: {missing}"}, "llm_call_ids": [],
                "technical": _technical("none (abstained before retrieval)", [], [], idx)}
    # rare-term guard: a content word that appears nowhere in the corpus means the fact is absent
    absent = [t for t in tokens(question) if len(t) > 3 and not t.isdigit() and t not in QUALIFIERS
              and idx.df.get(t, 0) == 0 and t not in idx.corpus_lower]
    calls: list = []
    from app.llm import router
    use_llm = bool(idx.chunks) and router.prompt_available("ask.answer")
    queries = _rewrite(question, calls) if use_llm else [question]
    hits = retrieve_multi(idx, queries, scope)
    gen = None
    technical: dict = {}
    if use_llm and hits and not absent:
        gen = _llm_generate(idx, question, hits, history, technical, calls)
    if gen is not None:
        out = _finish_llm(idx, question, gen, hits, calls, technical, queries)
    else:
        out = _finish_extractive(idx, question, hits, absent, calls, queries)
    out["latency_ms_ask"] = int((time.perf_counter() - t0) * 1000)
    return out


def _finish_llm(idx, question, gen, hits, calls, technical, queries) -> dict:
    model = calls[-1].model if calls else "unknown"
    if gen["abstain"]:
        reason = gen["abstain_reason"]
        tech = _technical(model, calls, hits, idx, technical | {"queries": queries, "grounding": []})
        return {"answer": f"I couldn't find this in your documents. {reason}".strip(), "abstain": True, "abstain_reason": reason,
                "claims": [], "sources": [], "status": "abstained", "confidence": _confidence(0, 0, hits, "llm"),
                "follow_ups": gen.get("follow_ups", []), "grounding_report": {"status": "abstained", "generator": "llm", "reason": reason},
                "llm_call_ids": [c.call_id for c in calls if c.call_id], "technical": tech}
    kept, sources, removed, report = _verify_llm(idx, gen, calls)
    total = len(gen["claims"])
    tech = _technical(model, calls, hits, idx, technical | {"queries": queries, "grounding": report})
    ids = [c.call_id for c in calls if c.call_id]
    if not kept or removed > total / 2:
        return {"answer": "I couldn't verify an answer from your documents.", "abstain": True, "abstain_reason": "verification_failed",
                "claims": [], "sources": [], "status": "abstained", "confidence": _confidence(0, max(total, 1), hits, "llm"),
                "grounding_report": {"status": "abstained", "generator": "llm", "removed": removed, "claims": report},
                "llm_call_ids": ids, "technical": tech}
    answer = " ".join(f"{k['text']} [{']['.join(k['source_ids'])}]" for k in kept)      # rebuilt from verified claims only
    partial = sum(1 for k in kept if k["partial"])
    status_line = f"All {len(kept)} facts checked against sources" if not removed else \
        f"{removed} statement{'s' if removed > 1 else ''} could not be verified and {'were' if removed > 1 else 'was'} removed"
    return {"answer": answer, "abstain": False, "claims": [{k2: v for k2, v in k.items() if k2 != "partial"} for k in kept],
            "sources": sources, "follow_ups": gen.get("follow_ups", []),
            "status": "partially_verified" if (removed or partial) else "answered",
            "confidence": _confidence(len(kept), total, hits, "llm", partial),
            "grounding_report": {"status": status_line, "generator": "llm", "claims_checked": total, "removed": removed, "claims": report},
            "llm_call_ids": ids, "technical": tech}


def _finish_extractive(idx, question, hits, absent, calls, queries) -> dict:
    gen = generate(idx, question, hits) if hits else {"abstain": True, "abstain_reason": "No documents indexed.", "claims": []}
    if absent and not gen["abstain"]:
        gen = {"abstain": True, "abstain_reason": f"Nothing in your documents mentions: {', '.join(absent)}.", "claims": []}
    thr = get_settings().citation_match_threshold
    sources, kept, removed, report = [], [], 0, []
    for cl in gen["claims"]:
        c = cl["chunk"]
        q = match_score(cl["quote"], c.raw_text)
        ok_quote = q >= thr
        nums_ok = all(any(abs(n - m) < 1e-6 for m in numbers_in(c.raw_text)) for n in numbers_in(cl["text"]))
        report.append({"claim": cl["text"], "quote_match_pct": round(q * 100, 1), "numbers_ok": nums_ok, "judge": "not_run",
                       "ok": ok_quote and nums_ok})
        if not (ok_quote and nums_ok):
            removed += 1
            continue
        sid = f"S{len(sources) + 1}"
        src = {"id": sid, "type": c.kind, "quote": cl["quote"], "verified": True, "match_score": round(q, 3)}
        if c.kind == "document":
            src |= {"filename": c.meta["filename"], "page": c.meta["page"], "line_start": cl["loc"].get("line", c.meta["line_start"]),
                    "line_end": cl["loc"].get("line", c.meta["line_end"]), "bbox": c.meta.get("bbox"), "document_id": c.meta.get("document_id")}
        else:
            src |= {"agent": c.meta["agent"], "run_id": c.meta["run_id"], "description": "decision record"}
        sources.append(src)
        kept.append({"text": cl["text"], "source_ids": [sid], "quote": cl["quote"]})
    model = "extractive (no LLM)"
    tech = _technical(model, calls, hits, idx, {"queries": queries, "grounding": report,
                                                "context_order": [s["id"] for s in sources]})
    ids = [c.call_id for c in calls if c.call_id]
    retrieved = [{k: h[k] for k in ("sparse", "dense", "fused", "rerank")} for h in hits]
    if gen["abstain"]:
        reason = gen["abstain_reason"]
        ans = reason if not kept else f"{reason} The closest evidence: {kept[0]['text']} [S1]"
        return {"answer": ans, "abstain": True, "abstain_reason": reason, "claims": kept, "sources": sources, "status": "abstained",
                "confidence": _confidence(len(kept), max(len(gen["claims"]), 1), hits, "rules"),
                "grounding_report": {"status": "abstained", "claims_checked": len(kept), "removed": removed, "retrieved": retrieved,
                                     "generator": "extractive"}, "llm_call_ids": ids, "technical": tech}
    if not kept or removed > len(gen["claims"]) / 2:
        return {"answer": "I couldn't verify an answer from your documents.", "abstain": True, "abstain_reason": "verification_failed",
                "claims": [], "sources": [], "status": "abstained", "confidence": _confidence(0, 1, hits, "rules"),
                "grounding_report": {"status": "abstained", "removed": removed, "generator": "extractive"}, "llm_call_ids": ids,
                "technical": tech}
    answer = " ".join(f"{k['text']} [{k['source_ids'][0]}]" for k in kept)
    status = f"All {len(kept)} facts checked" if not removed else f"{removed} statement(s) could not be verified and were removed"
    return {"answer": answer, "abstain": False, "claims": kept, "sources": sources,
            "status": "partially_verified" if removed else "answered",
            "confidence": _confidence(len(kept), len(gen["claims"]), hits, "rules"),
            "grounding_report": {"status": status, "claims_checked": len(kept), "removed": removed, "generator": "extractive",
                                 "retrieved": retrieved}, "llm_call_ids": ids, "technical": tech}
