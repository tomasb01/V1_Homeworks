"""Measure document search: BM25 vs vectors vs hybrid, on the 20 questions of tests/rag_eval_set.py.

    uv run python scripts/eval_rag.py             # needs the AI gateway (embeddings)
    uv run python scripts/eval_rag.py --show      # also list every question that missed
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from rag_eval_set import EVAL_SET  # noqa: E402

from restaurant.rag import load_index  # noqa: E402
from restaurant.vector_search import DocSearch, EmbeddingError, GatewayEmbedder  # noqa: E402


def measure(search: DocSearch, mode: str, show: bool) -> dict:
    r = {"doc_top1": 0, "doc_top3": 0, "sec_top1": 0, "sec_top3": 0}
    for question, doc, section in EVAL_SET:
        hits, _ = search.search(question, 3, mode)
        ranked = [(h.chunk.source.split("/")[-1], h.chunk.section) for h in hits]
        r["doc_top1"] += bool(ranked) and ranked[0][0] == doc
        r["doc_top3"] += doc in [x[0] for x in ranked]
        r["sec_top1"] += bool(ranked) and ranked[0] == (doc, section)
        r["sec_top3"] += (doc, section) in ranked
        if show and (doc, section) not in ranked:
            print(f"   [{mode}] missed: {question}  -> {ranked[0] if ranked else None}")
    return r


def main() -> None:
    show = "--show" in sys.argv
    search = DocSearch(load_index(), GatewayEmbedder())
    n = len(EVAL_SET)
    print(f"{n} questions, 3 results each\n")
    print(f"{'method':8} | doc top-1 | doc top-3 | section top-1 | section top-3")
    try:
        for mode in ("bm25", "vector", "hybrid"):
            r = measure(search, mode, show)
            print(f"{mode:8} | {r['doc_top1']:>6}/{n} | {r['doc_top3']:>6}/{n} | {r['sec_top1']:>10}/{n} | {r['sec_top3']:>10}/{n}")
    except EmbeddingError as e:
        raise SystemExit(f"\nVectors need the AI gateway: {e}")


if __name__ == "__main__":
    main()
