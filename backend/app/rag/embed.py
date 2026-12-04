"""Dense embeddings and the cross-encoder reranker for retrieval (spec 10.2 step 4, 10.4 step 4).

EMBEDDING_PROVIDER
- `local` (default): sentence-transformers `EMBEDDING_MODEL` (BAAI/bge-m3, normalised, 1024-d). It is loaded
  only if the weights are already on this machine (a directory path, or the Hugging Face cache), or when
  EMBEDDING_AUTO_DOWNLOAD=true - the first run then downloads about 2.3 GB (and ~2.3 GB more for the reranker).
  If the package or the weights are missing, the built-in LSA embedder is used and a notice is logged once.
- `lsa`: word TF-IDF + truncated SVD fitted on the project's own chunks (no download, deterministic). Its vectors
  depend on the corpus, so they are not persisted to `chunks.embedding`.
- `hashing`: stable 1024-d hashed word/bigram vectors (no download, deterministic, corpus-independent); persisted.
- `openai` / `voyage`: not wired in this release (company documents may not leave the machine without an approved
  provider); falls back to LSA with a notice.

Stable embedders (`stable = True`) are cached by chunk text hash in the `chunks` table (embedding + embedding_model)."""
from __future__ import annotations

import logging
import os
from functools import lru_cache

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import HashingVectorizer, TfidfVectorizer

from app.config import get_settings

log = logging.getLogger("rag.embed")
_NOTICED: set[str] = set()


def _notice(msg: str) -> None:
    if msg not in _NOTICED:
        _NOTICED.add(msg)
        log.info(msg)


class LSAEmbedder:
    name = "lsa-128"
    stable = False
    dim = None

    def fit(self, texts: list[str]) -> np.ndarray:
        self.vec = TfidfVectorizer(sublinear_tf=True, ngram_range=(1, 2), min_df=1, stop_words="english")
        X = self.vec.fit_transform(texts)
        k = max(2, min(128, X.shape[0] - 1, X.shape[1] - 1))
        self.svd = TruncatedSVD(n_components=k, random_state=42)
        return self._norm(self.svd.fit_transform(X))

    def encode(self, texts: list[str]) -> np.ndarray:
        return self._norm(self.svd.transform(self.vec.transform(texts)))

    @staticmethod
    def _norm(m: np.ndarray) -> np.ndarray:
        n = np.linalg.norm(m, axis=1, keepdims=True)
        return m / np.where(n == 0, 1, n)


class HashingEmbedder:
    """Corpus-independent, so vectors can be cached by text hash and stored in pgvector (1024-d)."""
    name = "hashing-1024"
    stable = True

    def __init__(self, dim: int = 1024):
        self.dim = dim
        self.vec = HashingVectorizer(n_features=dim, ngram_range=(1, 2), alternate_sign=False, norm="l2", stop_words="english")

    def fit(self, texts: list[str]) -> np.ndarray:
        return self.encode(texts)

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.vec.transform(texts).toarray(), dtype=np.float32)


class SentenceTransformerEmbedder:
    stable = True

    def __init__(self, path: str):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(path, device="cpu")
        self.name = os.path.basename(path.rstrip("/\\")) if os.path.isdir(path) else path
        self.dim = self.model.get_sentence_embedding_dimension()

    def fit(self, texts):
        return self.encode(texts)

    def encode(self, texts):
        return np.asarray(self.model.encode(list(texts), normalize_embeddings=True, batch_size=16))


def _auto_download() -> bool:
    return os.getenv("EMBEDDING_AUTO_DOWNLOAD", "false").lower() in ("1", "true", "yes")


@lru_cache(maxsize=8)
def locally_available(model: str) -> str | None:
    """Path or repo id of a sentence-transformers model that can load with no network; None otherwise."""
    if os.path.isdir(model):
        return model
    try:
        import importlib.util
        if importlib.util.find_spec("sentence_transformers") is None:
            return None
    except Exception:
        return None
    if _auto_download():
        return model
    try:
        from huggingface_hub import try_to_load_from_cache
        hit = try_to_load_from_cache(model, "config.json")
        return model if isinstance(hit, str) else None
    except Exception:
        return None


@lru_cache(maxsize=4)
def _st(model: str):
    return SentenceTransformerEmbedder(model)


def make_embedder():
    prov = (os.getenv("EMBEDDING_PROVIDER") or get_settings().embedding_provider or "local").lower()
    if prov == "hashing":
        return HashingEmbedder(get_settings().embedding_dim)
    if prov == "lsa":
        return LSAEmbedder()
    if prov == "local":
        model = os.getenv("EMBEDDING_MODEL") or get_settings().embedding_model
        where = locally_available(model)
        if where:
            try:
                if not _auto_download():
                    os.environ.setdefault("HF_HUB_OFFLINE", "1")         # never reach the network for a cached model
                return _st(where)
            except Exception as e:                                       # pragma: no cover - depends on local weights
                _notice(f"Embedding model {model} could not load ({e}); using the built-in LSA embedder.")
                return LSAEmbedder()
        _notice(f"Embedding model {model} is not on this machine (set EMBEDDING_AUTO_DOWNLOAD=true to fetch ~2.3 GB); "
                "using the built-in LSA embedder.")
        return LSAEmbedder()
    _notice(f"EMBEDDING_PROVIDER={prov} is not wired in this release; using the built-in LSA embedder.")
    return LSAEmbedder()


# ------------------------------------------------------------------ reranker (10.4 step 4)
class CrossEncoderReranker:
    def __init__(self, model: str):
        from sentence_transformers import CrossEncoder
        self.model = CrossEncoder(model, device="cpu")
        self.name = model

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        raw = np.asarray(self.model.predict([(query, t) for t in texts]), dtype=float)
        return list(1.0 / (1.0 + np.exp(-raw)))                          # 0-1, comparable to RETRIEVAL_MIN_RERANK_SCORE


@lru_cache(maxsize=2)
def _ce(model: str):
    return CrossEncoderReranker(model)


def make_reranker():
    """Cross-encoder when sentence-transformers and the weights are local; None means the lexical reranker."""
    if (os.getenv("EMBEDDING_PROVIDER") or get_settings().embedding_provider or "local").lower() != "local":
        return None
    model = os.getenv("RERANKER_MODEL") or get_settings().reranker_model
    where = locally_available(model)
    if not where:
        _notice(f"Reranker {model} is not on this machine; using the lexical reranker.")
        return None
    try:
        return _ce(where)
    except Exception as e:                                               # pragma: no cover
        _notice(f"Reranker {model} could not load ({e}); using the lexical reranker.")
        return None
