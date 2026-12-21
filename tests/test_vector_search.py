import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from rag_eval_set import EVAL_SET  # noqa: E402

from restaurant.rag import DocIndex, Hit, chunk_markdown, load_index  # noqa: E402
from restaurant.vector_search import (  # noqa: E402
    DocSearch, EmbeddingError, GatewayEmbedder, load_or_embed, normalize_vector, reciprocal_rank_fusion,
)

DOCS = (chunk_markdown("docs/kachna.md", "# Kachna\n## Postup\nPečeme 90 minut při 170 stupních") +
        chunk_markdown("docs/gulas.md", "# Guláš\n## Postup\nDusíme guláš s cibulí") +
        chunk_markdown("docs/dodavatel.md", "# Dodavatel\n## Podmínky\nMinimální objednávka 1500 Kč"))
# "concepts" the fake model knows: a text gets a 1 on the axis of every group whose word it contains
GROUPS = [["peče", "pečeme", "minut", "dlouho"], ["guláš", "dusíme"], ["objednávka", "minimální"]]


class FakeEmbedder:
    """A model with three ideas, so the tests can say exactly what is 'close in meaning'."""

    def __init__(self, fingerprint="fake|dim=3"):
        self._fp, self.calls = fingerprint, []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [normalize_vector([float(any(w in t.lower() for w in g)) for g in GROUPS]) or [0.0] * 3
                for t in texts]

    def fingerprint(self):
        return self._fp


class DownEmbedder(FakeEmbedder):
    def embed(self, texts):
        self.calls.append(list(texts))
        raise EmbeddingError("connection refused")


@pytest.fixture
def cache(tmp_path):
    return tmp_path / "vectors.json"


def search_for(embedder, cache, clock=None):
    kwargs = {"clock": clock} if clock else {}
    return DocSearch(DocIndex(DOCS), embedder, cache, **kwargs)


# ------------------------------------------------------------ what vectors add

def test_vectors_find_meaning_when_no_word_matches(cache):
    s = search_for(FakeEmbedder(), cache)
    question = "jak dlouho se peče"   # shares no word with the document (peče != pečeme)
    assert s.bm25.search(question) == []
    hits, method = s.search(question, 1, "vector")
    assert (hits[0].chunk.source, method) == ("docs/kachna.md", "vector")
    hits, method = s.search(question, 1, "hybrid")
    assert (hits[0].chunk.source, method) == ("docs/kachna.md", "hybrid")


def test_hybrid_keeps_a_word_match_that_vectors_miss(cache):
    s = search_for(FakeEmbedder(), cache)
    hits, _ = s.search("cibulí", 3, "hybrid")      # the fake model has no idea of onions
    assert hits[0].chunk.source == "docs/gulas.md"


def test_reciprocal_rank_fusion_rewards_agreement():
    a, b, c = (DOCS[0], DOCS[1], DOCS[2])
    # list 1: a, b      list 2: c, b, a
    merged = reciprocal_rank_fusion([[Hit(a, 9), Hit(b, 5)], [Hit(c, 0.9), Hit(b, 0.8), Hit(a, 0.1)]])
    scores = {h.chunk: h.score for h in merged}
    assert scores[a] == pytest.approx(1 / 61 + 1 / 63)   # 1st + 3rd
    assert scores[b] == pytest.approx(1 / 62 + 1 / 62)   # 2nd + 2nd
    assert scores[c] == pytest.approx(1 / 61)            # 1st in one list only
    assert [h.chunk for h in merged] == [a, b, c]        # in both lists beats first in one


def test_unknown_mode_is_an_error(cache):
    with pytest.raises(ValueError, match="unknown search mode"):
        search_for(FakeEmbedder(), cache).search("x", 3, "magic")


# ------------------------------------------------------------ cache and fingerprint

def test_vectors_are_computed_once_and_reused(cache):
    first = FakeEmbedder()
    load_or_embed(DOCS, first, cache)
    assert len(first.calls) == 1 and len(first.calls[0]) == 3
    second = FakeEmbedder()
    load_or_embed(DOCS, second, cache)
    assert second.calls == []


def test_a_new_model_behind_the_alias_recomputes_everything(cache):
    load_or_embed(DOCS, FakeEmbedder("model-a|dim=3"), cache)
    swapped = FakeEmbedder("model-b|dim=3")
    load_or_embed(DOCS, swapped, cache)
    assert len(swapped.calls[0]) == 3
    assert json.loads(cache.read_text())["fingerprint"] == "model-b|dim=3"


def test_after_an_edit_only_the_changed_chunk_is_embedded_again(cache):
    load_or_embed(DOCS, FakeEmbedder(), cache)
    edited = DOCS[:2] + chunk_markdown("docs/dodavatel.md", "# Dodavatel\n## Podmínky\nMinimální objednávka 2000 Kč")
    e = FakeEmbedder()
    load_or_embed(edited, e, cache)
    assert len(e.calls) == 1 and len(e.calls[0]) == 1 and "2000" in e.calls[0][0]


def test_a_broken_cache_file_is_ignored(cache):
    cache.write_text("{not json")
    e = FakeEmbedder()
    assert len(load_or_embed(DOCS, e, cache)) == 3


# ------------------------------------------------------------ gateway down

def test_hybrid_falls_back_to_bm25_and_says_so(cache):
    s = search_for(DownEmbedder(), cache)
    hits, method = s.search("minimální objednávka", 1, "hybrid")
    assert hits[0].chunk.source == "docs/dodavatel.md"
    assert method.startswith("bm25 (fallback: ") and "connection refused" in method


def test_after_a_failure_the_gateway_is_left_alone_for_a_while(cache):
    now = [100.0]
    down = DownEmbedder()
    s = search_for(down, cache, clock=lambda: now[0])
    s.search("objednávka", 1)
    calls_after_first = len(down.calls)
    s.search("objednávka", 1)
    assert len(down.calls) == calls_after_first            # no second timeout for the agent to wait
    now[0] += 31
    s.search("objednávka", 1)
    assert len(down.calls) > calls_after_first             # tried again after the cooldown


def test_vector_mode_does_not_hide_the_failure(cache):
    with pytest.raises(EmbeddingError):
        search_for(DownEmbedder(), cache).search("objednávka", 1, "vector")


def test_without_an_embedder_it_is_plain_bm25():
    assert DocSearch(DocIndex(DOCS)).search("guláš", 1)[1] == "bm25"


# ------------------------------------------------------------ the gateway client

def make(handler, **kw):
    kw.setdefault("api_key", "test-key")
    return GatewayEmbedder(base_url="http://gw/v1", alias="emb", client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def test_gateway_embedder_sends_alias_and_key_and_returns_unit_vectors_in_order():
    seen = {}

    def handler(request):
        seen["auth"], seen["body"] = request.headers["authorization"], json.loads(request.content)
        return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0, 4]}, {"index": 0, "embedding": [3, 0]}]})

    vectors = make(handler).embed(["a", "b"])
    assert seen == {"auth": "Bearer test-key", "body": {"model": "emb", "input": ["a", "b"]}}
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(500, text="boom"),
    lambda r: httpx.Response(200, json={"oops": 1}),
    lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]}),  # one vector for two texts
])
def test_bad_gateway_answers_become_embedding_errors(handler):
    with pytest.raises(EmbeddingError):
        make(handler).embed(["a", "b"])


def test_unreachable_gateway_and_missing_key_become_embedding_errors(monkeypatch):
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)  # .env may define one
    def refuse(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(EmbeddingError, match="not available"):
        make(refuse).embed(["a"])
    with pytest.raises(EmbeddingError, match="LITELLM_API_KEY"):
        make(lambda r: httpx.Response(200), api_key=None).embed(["a"])


def test_fingerprint_names_the_model_behind_the_alias_and_the_vector_width():
    def handler(request):
        if request.url.path == "/model/info":
            return httpx.Response(200, json={"data": [{"model_name": "emb", "litellm_params": {"model": "ollama/bge-m3"}}]})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0, 0, 0]}]})

    assert make(handler).fingerprint() == "ollama/bge-m3|dim=4"


def test_fingerprint_admits_when_it_cannot_see_the_model():
    def handler(request):
        if request.url.path == "/model/info":
            return httpx.Response(403)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0]}]})

    assert make(handler).fingerprint() == "unresolved:emb|dim=2"


# ------------------------------------------------------------ the real model (skipped without the gateway)

def _gateway_up() -> bool:
    try:
        GatewayEmbedder(timeout=3).embed(["ping"])
        return True
    except EmbeddingError:
        return False


@pytest.mark.skipif(not _gateway_up(), reason="AI gateway with an embedding model is not running")
def test_hybrid_search_with_the_real_model_does_not_regress(tmp_path):
    search = DocSearch(load_index(), GatewayEmbedder(), tmp_path / "v.json")
    n = len(EVAL_SET)
    doc_top3 = sec_top3 = 0
    for question, doc, section in EVAL_SET:
        hits, method = search.search(question, 3, "hybrid")
        assert method == "hybrid"
        ranked = [(h.chunk.source.split("/")[-1], h.chunk.section) for h in hits]
        doc_top3 += doc in [r[0] for r in ranked]
        sec_top3 += (doc, section) in ranked
    # measured with bge-m3: document top-3 20/20, section top-3 19/20
    assert doc_top3 == n and sec_top3 >= 18
