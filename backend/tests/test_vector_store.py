import os
from types import SimpleNamespace

os.environ.setdefault("OPENAI_API_KEY", "sk-test")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

from app.models.paper import ParsedPaper
from app.services.vector_store import EMBEDDING_MODEL, VectorStore


class FakeCollection:
    def __init__(self):
        self.records = {}
        self.query_results = {
            "ids": [["p1"]],
            "metadatas": [[{"title": "Attention Is All You Need"}]],
            "distances": [[0.12]],
        }

    def count(self):
        return len(self.records)

    def upsert(self, ids, embeddings, metadatas):
        for i, paper_id in enumerate(ids):
            self.records[paper_id] = {
                "embedding": embeddings[i],
                "metadata": metadatas[i],
            }

    def query(self, query_embeddings, n_results):
        self.last_query = (query_embeddings, n_results)
        return self.query_results


class FakeChromaClient:
    def __init__(self, collection):
        self.collection = collection

    def get_or_create_collection(self, name, metadata):
        self.collection_name = name
        self.collection_metadata = metadata
        return self.collection


def make_store():
    store = VectorStore.__new__(VectorStore)
    store._client = None
    store._collection = None
    return store


def fake_embedding_response(value):
    data = SimpleNamespace(embedding=[value])
    return SimpleNamespace(data=[data])


def test_index_paper_upserts_embedding(monkeypatch):
    store = make_store()
    collection = FakeCollection()
    store._client = FakeChromaClient(collection)
    store.init_collection()

    created = SimpleNamespace(
        embeddings=SimpleNamespace(
            create=lambda model, input: fake_embedding_response(0.75)
        )
    )
    monkeypatch.setattr(
        "app.services.vector_store.OpenAI", lambda api_key: created
    )
    paper = ParsedPaper(
        paper_id="p1",
        title="Paper",
        authors=["Author One", "Author Two"],
        year=2024,
        arxiv_id="2501.00001",
        filename="p1.pdf",
        abstract="A paper abstract.",
    )

    store.index_paper(paper)
    store.index_paper(paper)

    assert list(collection.records) == ["p1"]
    assert collection.records["p1"]["embedding"] == [0.75]
    assert collection.records["p1"]["metadata"] == {
        "title": "Paper",
        "authors": "Author One, Author Two",
        "year": 2024,
        "arxiv_id": "2501.00001",
    }


def test_index_paper_skips_empty_abstract():
    store = make_store()
    collection = FakeCollection()
    store._client = FakeChromaClient(collection)
    store._collection = collection
    paper = ParsedPaper(
        paper_id="p2", title="Paper", filename="p2.pdf", abstract=" "
    )

    store.index_paper(paper)

    assert collection.records == {}


def test_semantic_search_returns_top_k(monkeypatch):
    store = make_store()
    collection = FakeCollection()
    store._client = FakeChromaClient(collection)
    store._collection = collection
    created = SimpleNamespace(
        embeddings=SimpleNamespace(
            create=lambda model, input: fake_embedding_response(0.25)
        )
    )
    monkeypatch.setattr("app.services.vector_store.OpenAI", lambda api_key: created)

    results = store.semantic_search("attention", k=3)

    assert collection.last_query == ([[0.25]], 3)
    assert results == [
        {
            "paper_id": "p1",
            "title": "Attention Is All You Need",
            "distance": 0.12,
        }
    ]


def test_index_paper_respects_embedding_model(monkeypatch):
    captured = {}

    def create(model, input):
        captured["model"] = model
        captured["input"] = input
        return fake_embedding_response(0.1)

    store = make_store()
    collection = FakeCollection()
    store._client = FakeChromaClient(collection)
    store._collection = collection
    created = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    monkeypatch.setattr("app.services.vector_store.OpenAI", lambda api_key: created)
    paper = ParsedPaper(
        paper_id="p3", title="Paper", filename="p3.pdf", abstract=" abstract."
    )

    store.index_paper(paper)

    assert captured["model"] == EMBEDDING_MODEL
    assert captured["input"] == " abstract."
