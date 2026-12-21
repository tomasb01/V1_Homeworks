import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from rag_eval_set import EVAL_SET  # noqa: E402

from restaurant.rag import DocIndex, chunk_markdown, load_index, normalize, search_documents  # noqa: E402


@pytest.fixture(scope="module")
def index():
    return load_index()


def test_normalize_removes_diacritics_endings_and_stop_words():
    assert normalize("Kachní stehno na pomerančích") == ["kachn", "stehn", "pomer"]
    assert normalize("kachna kachní kachnu")[0] == normalize("kachna")[0] == "kachn"
    assert normalize("minimální minimum") == ["minim", "minim"]
    assert normalize("Kolik je to a na?") == []


def test_chunking_cuts_at_sections_and_keeps_the_title():
    md = "# Titul\n\núvodní věta\n\n## Jedna\ntext 1\n\n## Dvě\ntext 2\n"
    chunks = chunk_markdown("docs/x.md", md)
    assert [(c.section, c.text) for c in chunks] == [("Úvod", "úvodní věta"), ("Jedna", "text 1"), ("Dvě", "text 2")]
    assert {c.title for c in chunks} == {"Titul"}
    assert chunks[1].citation == "docs/x.md > Jedna"


def test_all_documents_are_indexed(index):
    sources = {c.source for c in index.chunks}
    assert len(sources) == 11 and all(s.startswith("docs/") for s in sources)


def test_search_ranks_the_matching_chunk_first_and_orders_by_score():
    idx = DocIndex(chunk_markdown("docs/a.md", "# A\n## kachna\npečená kachna s pomeranči") +
                   chunk_markdown("docs/b.md", "# B\n## guláš\nvepřový guláš s cibulí"))
    hits = idx.search("kachna", k=5)
    assert [h.chunk.source for h in hits] == ["docs/a.md"]  # guláš shares no word: not returned
    assert idx.search("guláš cibule")[0].chunk.source == "docs/b.md"


def test_nothing_matches_gives_an_empty_list(index):
    assert index.search("xyzzy plugh") == []


def test_search_is_deterministic(index):
    q = "dodací lhůta"
    assert [h.citation for h in index.search(q, 5)] == [h.citation for h in index.search(q, 5)]


def test_search_documents_validates_input():
    with pytest.raises(ValueError, match="empty"):
        search_documents("")
    with pytest.raises(ValueError, match="between 1 and 8"):
        search_documents("kachna", k=0)


def test_every_hit_has_a_citation_and_text(index):
    for h in search_documents("alergeny", 5):
        assert h["citation"].startswith("docs/") and " > " in h["citation"] and h["text"]


# ---- retrieval quality: measured on 20 real questions (tests/rag_eval_set.py)

def _rank(index, question):
    return [(h.chunk.source.split("/")[-1], h.chunk.section) for h in index.search(question, 3)]


def test_retrieval_quality_does_not_regress(index):
    n = len(EVAL_SET)
    doc_top1 = doc_top3 = sec_top3 = 0
    misses = []
    for question, doc, section in EVAL_SET:
        ranked = _rank(index, question)
        doc_top1 += bool(ranked) and ranked[0][0] == doc
        doc_top3 += doc in [r[0] for r in ranked]
        found = (doc, section) in ranked
        sec_top3 += found
        if not found:
            misses.append(question)
    # measured: document top-1 18/20, document top-3 20/20, section top-3 18/20
    assert doc_top3 == n, "the right document must always be among the 3 hits"
    assert doc_top1 >= 17, f"document top-1 dropped to {doc_top1}/{n}"
    assert sec_top3 >= 17, f"section top-3 dropped to {sec_top3}/{n}; missed: {misses}"
