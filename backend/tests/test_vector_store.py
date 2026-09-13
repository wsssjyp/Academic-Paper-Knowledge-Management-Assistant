import threading
from types import SimpleNamespace

from app.config import settings
from app.models.paper import ParsedPaper, TagSet
from app.services.bm25_index import Bm25Index
from app.services.vector_store import VectorStore


class FakePoint:
    def __init__(self, point_id: str, payload: dict) -> None:
        self.id = point_id
        self.payload = payload


class FakeQdrantClient:
    def __init__(self, exists: bool = True) -> None:
        self.exists = exists
        self.points = {}
        self.query_results = {"dense": [], "sparse": []}
        self.query_calls = []
        self.vector_updates = []
        self.created = None

    def collection_exists(self, _collection_name: str) -> bool:
        return self.exists

    def create_collection(self, **kwargs):
        self.created = kwargs
        self.exists = True

    def count(self, _collection_name: str):
        return SimpleNamespace(count=len(self.points))

    def upsert(self, collection_name, points, wait):
        for point in points:
            self.points[point.id] = point

    def query_points(self, collection_name, query, using, limit, with_payload):
        self.query_calls.append((using, query, limit))
        return SimpleNamespace(points=self.query_results.get(using, []))

    def scroll(self, collection_name, limit, offset, with_payload, with_vectors):
        return list(self.points.values()), None

    def update_vectors(self, collection_name, points, wait):
        self.vector_updates.append(points)


def make_store(tmp_path, client: FakeQdrantClient | None = None) -> VectorStore:
    store = VectorStore.__new__(VectorStore)
    store._client = client or FakeQdrantClient()
    store._collection_name = "papers"
    store._bm25 = Bm25Index(tmp_path / "bm25_index.json")
    store._write_lock = threading.RLock()
    return store


def make_paper(
    paper_id: str = "p1",
    title: str = "Paper",
    abstract: str = "attention",
) -> ParsedPaper:
    return ParsedPaper(
        paper_id=paper_id,
        title=title,
        authors=["Author One", "Author Two"],
        year=2024,
        arxiv_id="2501.00001",
        filename=f"{paper_id}.pdf",
        abstract=abstract,
    )


def test_index_paper_upserts_dense_and_sparse(tmp_path, monkeypatch) -> None:
    client = FakeQdrantClient()
    store = make_store(tmp_path, client)
    monkeypatch.setattr(
        store,
        "_embed_texts",
        lambda texts: [[0.1, 0.2] for _ in texts],
    )

    store.index_paper(make_paper())

    assert len(client.points) == 1
    point = next(iter(client.points.values()))
    assert set(point.vector) == {"dense", "sparse"}
    assert point.payload["paper_id"] == "p1"
    assert point.payload["text"] == "Paper attention"
    assert point.payload["abstract"] == "attention"
    assert point.payload["tags"]["directions"] == []
    assert store._bm25.doc_count == 1
    assert len(client.vector_updates) == 1


def test_index_paper_persists_structured_tags(tmp_path, monkeypatch) -> None:
    client = FakeQdrantClient()
    store = make_store(tmp_path, client)
    monkeypatch.setattr(
        store,
        "_embed_texts",
        lambda texts: [[0.1, 0.2] for _ in texts],
    )
    paper = make_paper()
    paper.tags = TagSet(
        directions=["GraphRAG"],
        proposed_methods=["Hybrid Retrieval"],
        compared_methods=["Dense Retrieval"],
        datasets=["HotpotQA"],
        result_summaries=["HotpotQA | F1 | 70"],
        innovations=["RRF fusion"],
        raw_keywords=["retrieval"],
    )

    store.index_paper(paper)

    point = next(iter(client.points.values()))
    assert point.payload["tags"] == {
        "directions": ["GraphRAG"],
        "proposed_methods": ["Hybrid Retrieval"],
        "compared_methods": ["Dense Retrieval"],
        "datasets": ["HotpotQA"],
        "result_summaries": ["HotpotQA | F1 | 70"],
        "innovations": ["RRF fusion"],
        "raw_keywords": ["retrieval"],
    }


def test_index_paper_skips_blank_text(tmp_path, monkeypatch) -> None:
    client = FakeQdrantClient()
    store = make_store(tmp_path, client)
    monkeypatch.setattr(
        store,
        "_embed_texts",
        lambda texts: [[0.1] for _ in texts],
    )

    store.index_paper(make_paper(title=" ", abstract=" "))

    assert client.points == {}
    assert store._bm25.doc_count == 0


def test_hybrid_search_fuses_dense_and_sparse_results(tmp_path, monkeypatch) -> None:
    client = FakeQdrantClient()
    client.query_results["dense"] = [
        SimpleNamespace(
            id="d1",
            payload={
                "paper_id": "p1",
                "title": "Dense One",
                "abstract": "Dense abstract one",
                "tags": {"directions": ["Retrieval"]},
            },
        ),
        SimpleNamespace(
            id="d2",
            payload={
                "paper_id": "p2",
                "title": "Dense Two",
                "abstract": "Dense abstract two",
                "tags": {"directions": ["Retrieval"]},
            },
        ),
    ]
    client.query_results["sparse"] = [
        SimpleNamespace(
            id="s1",
            payload={
                "paper_id": "p2",
                "title": "Sparse Two",
                "abstract": "Sparse abstract two",
            },
        ),
        SimpleNamespace(
            id="s2",
            payload={
                "paper_id": "p3",
                "title": "Sparse Three",
                "abstract": "Sparse abstract three",
            },
        ),
    ]
    store = make_store(tmp_path, client)
    store._bm25.upsert_document("p1", "attention")
    monkeypatch.setattr(store, "_embed_texts", lambda texts: [[0.1] for _ in texts])

    results = store.hybrid_search("attention", k=3)

    assert [result["paper_id"] for result in results] == ["p2", "p1", "p3"]
    assert results[0]["rank"] == 1
    assert results[0]["score"] > results[1]["score"]
    assert results[0]["abstract"] == "Dense abstract two"
    assert results[0]["tags"]["directions"] == ["Retrieval"]


def test_hybrid_search_falls_back_when_dense_fails(tmp_path, monkeypatch) -> None:
    client = FakeQdrantClient()
    client.query_results["sparse"] = [
        SimpleNamespace(id="s1", payload={"paper_id": "p1", "title": "Sparse One"})
    ]
    store = make_store(tmp_path, client)
    store._bm25.upsert_document("p1", "attention")

    def fail_embedding(_texts):
        raise RuntimeError("embedding unavailable")

    monkeypatch.setattr(store, "_embed_texts", fail_embedding)

    results = store.hybrid_search("attention", k=3)

    assert results == [
        {
            "paper_id": "p1",
            "title": "Sparse One",
            "abstract": "",
            "tags": {
                "directions": [],
                "proposed_methods": [],
                "compared_methods": [],
                "datasets": [],
                "result_summaries": [],
                "innovations": [],
                "raw_keywords": [],
            },
            "rank": 1,
            "score": 1.0 / 61.0,
        }
    ]


def test_init_collection_uses_dynamic_embedding_dimension(
    tmp_path, monkeypatch
) -> None:
    client = FakeQdrantClient(exists=False)
    store = make_store(tmp_path, client)
    monkeypatch.setattr(
        store,
        "_embed_texts",
        lambda texts: [[1.0, 2.0, 3.0] for _ in texts],
    )

    store.init_collection()

    assert client.created is not None
    assert client.created["vectors_config"]["dense"].size == 3
    assert "sparse" in client.created["sparse_vectors_config"]


def test_init_collection_rebuilds_bm25_when_counts_differ(tmp_path) -> None:
    client = FakeQdrantClient()
    point = FakePoint(
        point_id="00000000-0000-0000-0000-000000000001",
        payload={"paper_id": "p2", "title": "Paper Two", "text": "attention"},
    )
    client.points[point.id] = point
    store = make_store(tmp_path, client)
    store._bm25.upsert_document("p1", "old text")

    store.init_collection()

    assert store._bm25.doc_count == 1
    assert store._bm25.validate(["p2"])
    assert len(client.vector_updates) == 1


def test_embed_texts_uses_configured_model(tmp_path, monkeypatch) -> None:
    captured = {}

    def create(model, input):
        captured["model"] = model
        captured["input"] = input
        return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1, 0.2])])

    created = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    def build_client(**kwargs):
        captured["client_kwargs"] = kwargs
        return created

    monkeypatch.setattr("app.services.vector_store.OpenAI", build_client)
    store = make_store(tmp_path)

    vectors = store._embed_texts(["attention"])

    assert vectors == [[0.1, 0.2]]
    assert captured["model"] == settings.embedding_model
    assert captured["input"] == ["attention"]
    assert captured["client_kwargs"]["base_url"] == settings.resolved_embedding_base_url
    assert captured["client_kwargs"]["api_key"] == settings.resolved_embedding_api_key
