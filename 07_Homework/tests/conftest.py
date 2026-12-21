import pytest


@pytest.fixture(autouse=True)
def hermetic_search(monkeypatch):
    """Tests never call the AI gateway unless a test says so: document search is BM25 only."""
    monkeypatch.setenv("RESTAURANT_SEARCH", "bm25")
    from restaurant import rag
    rag._search.clear()


@pytest.fixture(scope="session", autouse=True)
def drop_postgres_schemas():
    yield
    from helpers import drop_test_schemas
    drop_test_schemas()
