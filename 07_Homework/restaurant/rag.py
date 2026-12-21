"""Search in the restaurant's documents (docs/*.md) with BM25. No model needed.

    index = load_index()
    for hit in index.search("minimální objednávka Zelenina Novák", k=3):
        print(hit.citation, hit.score)

How it works
  1. Chunking: every markdown file is cut at its `## ` headings. A chunk is one
     section, so a hit is a short passage with a known place (file > section).
  2. Normalising: lower case, no diacritics, and every word cut to its first 5
     letters. Czech changes word endings a lot (kachna, kachní, kachnu), and the
     crude cut makes them one term. No stop word can win: a short list is dropped.
  3. BM25 ranks the chunks by the words of the query (title and section name
     are indexed too, so "alergeny" finds the allergen documents).

Every hit carries `citation` ("docs/dodavatele/zelenina-novak.md > Pravidla
objednávání"). The agent must quote it when it relies on a document.
"""

import math
import os
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

DEFAULT_DOCS = Path(__file__).resolve().parent.parent / "docs"

STOPWORDS = frozenset(
    "a i k o s u v z na do od po za se si je jsou by to ze pro ale ani jak co ma mit "
    "ten ta tak tam ktery ktera ktere kdy jen bez pri nebo kdyz byt jeho jeji "
    # question words: they are in every question and in no answer
    "kolik jaka jaky jake jaci kdo proc jak kde kam muzu musi".split())
STEM_LENGTH = 5


def normalize(text: str) -> list[str]:
    """'Kachní stehno na pomerančích' -> ['kachn', 'stehn', 'pomer']  (stop words dropped)."""
    plain = unicodedata.normalize("NFD", text.lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return [w[:STEM_LENGTH] for w in re.findall(r"[a-z0-9]+", plain) if w not in STOPWORDS]


@dataclass(frozen=True)
class Chunk:
    source: str      # path relative to the project, e.g. docs/dodavatele/zelenina-novak.md
    title: str       # the document's H1
    section: str     # the ## heading
    text: str

    @property
    def citation(self) -> str:
        return f"{self.source} > {self.section}"


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float

    @property
    def citation(self) -> str:
        return self.chunk.citation

    def as_dict(self) -> dict:
        c = self.chunk
        return {"citation": c.citation, "source": c.source, "title": c.title, "section": c.section,
                "text": c.text, "score": round(self.score, 3)}


def chunk_markdown(source: str, markdown: str) -> list[Chunk]:
    """Cut one document into sections. Text before the first `## ` is the section 'Úvod'."""
    title, section, buffer, chunks = source, "Úvod", [], []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            chunks.append(Chunk(source, title, section, body))
        buffer.clear()

    for line in markdown.splitlines():
        if line.startswith("# ") and title == source:
            title = line[2:].strip()
        elif line.startswith("## "):
            flush()
            section = line[3:].strip()
        else:
            buffer.append(line)
    flush()
    return chunks


class DocIndex:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75):
        if not chunks:
            raise ValueError("no documents to index")
        self.chunks, self.k1, self.b = chunks, k1, b
        # the title counts twice: a question about a dish should find that dish's document
        self.terms = [Counter(normalize(f"{c.title} {c.title} {c.section} {c.text}")) for c in chunks]
        self.lengths = [sum(t.values()) for t in self.terms]
        self.avg_length = sum(self.lengths) / len(chunks)
        df = Counter(term for t in self.terms for term in t)
        n = len(chunks)
        self.idf = {term: math.log(1 + (n - d + 0.5) / (d + 0.5)) for term, d in df.items()}

    def search(self, query: str, k: int = 3) -> list[Hit]:
        """The k best chunks for the query. Chunks that share no word with it are not returned."""
        query_terms = [t for t in normalize(query) if t in self.idf]
        hits = []
        for i, terms in enumerate(self.terms):
            score = 0.0
            for term in query_terms:
                tf = terms.get(term, 0)
                if tf:
                    norm = tf + self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avg_length)
                    score += self.idf[term] * tf * (self.k1 + 1) / norm
            if score > 0:
                hits.append(Hit(self.chunks[i], score))
        hits.sort(key=lambda h: (-h.score, h.chunk.source, h.chunk.section))
        return hits[:k]


def build_index(docs_dir: Path = DEFAULT_DOCS) -> DocIndex:
    root = docs_dir.parent
    chunks = []
    for path in sorted(docs_dir.rglob("*.md")):
        chunks += chunk_markdown(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
    return DocIndex(chunks)


@lru_cache(maxsize=4)
def _cached(docs_dir: str) -> DocIndex:
    return build_index(Path(docs_dir))


def load_index() -> DocIndex:
    """The index of the documents folder (env RESTAURANT_DOCS, default docs/), built once per process."""
    return _cached(str(Path(os.environ.get("RESTAURANT_DOCS", DEFAULT_DOCS))))


_search: dict[str, "DocSearch"] = {}


def get_search() -> "DocSearch":
    """The search of the documents folder, one per process. Mode from RESTAURANT_SEARCH (default hybrid)."""
    from restaurant.vector_search import DocSearch, GatewayEmbedder  # imported here: it imports this module

    key = str(Path(os.environ.get("RESTAURANT_DOCS", DEFAULT_DOCS)))
    if key not in _search:
        mode = os.environ.get("RESTAURANT_SEARCH", "hybrid")
        _search[key] = DocSearch(load_index(), None if mode == "bm25" else GatewayEmbedder())
    return _search[key]


def search_documents(query: str, k: int = 3) -> list[dict]:
    """Used by the MCP tool. Raises ValueError for a useless query."""
    if not query or not query.strip():
        raise ValueError("query is empty")
    if not 1 <= k <= 8:
        raise ValueError("k must be between 1 and 8")
    hits, method = get_search().search(query, k, os.environ.get("RESTAURANT_SEARCH", "hybrid"))
    return [{**h.as_dict(), "method": method} for h in hits]
