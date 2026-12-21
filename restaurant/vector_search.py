"""Vector search over the documents, and its hybrid with BM25.

Why both: BM25 finds the words you typed, vectors find the meaning. "Jak dlouho se
peče kachna" shares no word with "90 minut", but its vector is close to the vector
of the section that says it. Hybrid = both rankings merged (Reciprocal Rank Fusion).

The model that makes the vectors is behind the AI gateway, called by ALIAS
(EMBED_ALIAS, default 'restaurant-embed'). Three rules this file keeps:

  * Vectors are computed once and cached in data/doc_vectors.json together with a
    FINGERPRINT of the model (which model is behind the alias, and the vector width).
    If someone repoints the alias to another model, the old vectors would silently give
    nonsense rankings; a changed fingerprint makes us recompute them instead.
  * Only changed chunks are embedded again after a document edit.
  * If the gateway is down, search falls back to BM25 and says so (`method`), instead of
    failing. After a failure it does not try again for COOLDOWN seconds, so an agent is
    not made to wait for a timeout at every question.
"""

import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Protocol

import httpx
from dotenv import load_dotenv

from restaurant.rag import Chunk, DocIndex, Hit

load_dotenv()

CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "doc_vectors.json"
COOLDOWN = 30.0      # seconds without retrying the gateway after a failure
CANDIDATES = 10      # how many results each method contributes to the merge
RRF_K = 60           # the usual constant of Reciprocal Rank Fusion


class EmbeddingError(Exception):
    """The embedding model could not be reached or answered badly."""


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...
    def fingerprint(self) -> str: ...


def normalize_vector(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class GatewayEmbedder:
    """Embeddings from the AI gateway (OpenAI-compatible POST /v1/embeddings)."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None, alias: str | None = None,
                 timeout: float = 20.0, client: httpx.Client | None = None):
        self.base_url = (base_url or os.environ.get("LITELLM_BASE_URL", "http://localhost:24000/v1")).rstrip("/")
        self.api_key = api_key or os.environ.get("LITELLM_API_KEY", "")
        self.alias = alias or os.environ.get("EMBED_ALIAS", "restaurant-embed")
        self.timeout, self._client, self._fingerprint = timeout, client, None

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        if not self.api_key:
            raise EmbeddingError("LITELLM_API_KEY is not set")
        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            if self._client is not None:
                response = self._client.request(method, url, headers=headers, **kwargs)
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.request(method, url, headers=headers, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPError as e:
            raise EmbeddingError(f"embedding gateway not available ({type(e).__name__}: {e})") from None

    def embed(self, texts: list[str]) -> list[list[float]]:
        data = self._request("POST", f"{self.base_url}/embeddings", json={"model": self.alias, "input": texts})
        try:
            items = sorted(data.json()["data"], key=lambda x: x["index"])
            vectors = [normalize_vector(x["embedding"]) for x in items]
        except (KeyError, TypeError, ValueError):
            raise EmbeddingError("the gateway answered, but not with embeddings") from None
        if len(vectors) != len(texts):
            raise EmbeddingError(f"asked for {len(texts)} embeddings, got {len(vectors)}")
        return vectors

    def fingerprint(self) -> str:
        """Which model is behind the alias right now, and the real width of its vectors."""
        if self._fingerprint is None:
            deployment = f"unresolved:{self.alias}"
            try:
                info = self._request("GET", self.base_url.removesuffix("/v1") + "/model/info").json()
                for m in info.get("data", []):
                    if m.get("model_name") == self.alias:
                        deployment = m["litellm_params"]["model"]
            except (EmbeddingError, KeyError, TypeError, ValueError):
                pass  # an older proxy or a key without rights: the fingerprint says so
            width = len(self.embed(["fingerprint"])[0])
            self._fingerprint = f"{deployment}|dim={width}"
        return self._fingerprint


def chunk_key(c: Chunk) -> str:
    return hashlib.sha256(f"{c.title}\n{c.section}\n{c.text}".encode()).hexdigest()[:16]


def chunk_text(c: Chunk) -> str:
    return f"{c.title}\n{c.section}\n{c.text}"


def load_or_embed(chunks: list[Chunk], embedder: Embedder, cache_path: Path = CACHE_PATH) -> list[list[float]]:
    """Vectors of all chunks. Cached; only new or changed chunks are embedded."""
    fingerprint = embedder.fingerprint()
    cached: dict[str, list[float]] = {}
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text())
            if data.get("fingerprint") == fingerprint:
                cached = data["vectors"]
        except (ValueError, KeyError):
            cached = {}
    keys = [chunk_key(c) for c in chunks]
    missing = [(k, c) for k, c in zip(keys, chunks) if k not in cached]
    if missing:
        for (k, _), vec in zip(missing, embedder.embed([chunk_text(c) for _, c in missing])):
            cached[k] = vec
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({"fingerprint": fingerprint, "vectors": {k: cached[k] for k in keys}}))
    return [cached[k] for k in keys]


def reciprocal_rank_fusion(rankings: list[list[Hit]]) -> list[Hit]:
    """Merge rankings: a chunk scores 1/(60+rank) in every list it is in. Ties broken by position."""
    scores: dict[tuple[str, str], float] = {}
    chunks: dict[tuple[str, str], Chunk] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, 1):
            key = (hit.chunk.source, hit.chunk.section)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            chunks[key] = hit.chunk
    merged = [Hit(chunks[k], s) for k, s in scores.items()]
    merged.sort(key=lambda h: (-h.score, h.chunk.source, h.chunk.section))
    return merged


class DocSearch:
    """bm25 / vector / hybrid search with the fallback described at the top of this file."""

    def __init__(self, bm25: DocIndex, embedder: Embedder | None = None, cache_path: Path = CACHE_PATH,
                 clock=time.monotonic):
        self.bm25, self.embedder, self.cache_path, self.clock = bm25, embedder, cache_path, clock
        self._vectors: list[list[float]] | None = None
        self._down_until = 0.0

    def _vector_hits(self, query: str, k: int) -> list[Hit]:
        if self._vectors is None:
            self._vectors = load_or_embed(self.bm25.chunks, self.embedder, self.cache_path)
        q = self.embedder.embed([query])[0]
        scored = [Hit(c, dot(q, v)) for c, v in zip(self.bm25.chunks, self._vectors)]
        scored.sort(key=lambda h: (-h.score, h.chunk.source, h.chunk.section))
        return scored[:k]

    def search(self, query: str, k: int = 3, mode: str = "hybrid") -> tuple[list[Hit], str]:
        """Returns (hits, method). method says what really ran, e.g. 'hybrid' or 'bm25 (fallback: ...)'."""
        if mode == "bm25" or self.embedder is None:
            return self.bm25.search(query, k), "bm25"
        if mode not in ("vector", "hybrid"):
            raise ValueError(f"unknown search mode {mode!r}")
        try:
            if self.clock() < self._down_until:
                raise EmbeddingError("embedding gateway was not available a moment ago")
            vector_hits = self._vector_hits(query, CANDIDATES)
        except EmbeddingError as e:
            if mode == "vector":
                raise
            self._down_until = self.clock() + COOLDOWN
            return self.bm25.search(query, k), f"bm25 (fallback: {e})"
        if mode == "vector":
            return vector_hits[:k], "vector"
        return reciprocal_rank_fusion([self.bm25.search(query, CANDIDATES), vector_hits])[:k], "hybrid"
