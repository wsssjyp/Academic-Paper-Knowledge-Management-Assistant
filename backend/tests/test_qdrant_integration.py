import os
import threading
import uuid

import pytest
from qdrant_client import QdrantClient

from app.models.paper import ParsedPaper
from app.services.bm25_index import Bm25Index
from app.services.vector_store import VectorStore


@pytest.mark.integration
def test_qdrant_hybrid_round_trip(tmp_path, monkeypatch) -> None:
    if not os.getenv("RUN_QDRANT_INTEGRATION"):
        pytest.skip("set RUN_QDRANT_INTEGRATION=1 to use a real Qdrant service")

    collection_name = f"papers_test_{uuid.uuid4().hex}"
    client = QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"))
    store = VectorStore.__new__(VectorStore)
    store._client = client
    store._collection_name = collection_name
    store._bm25 = Bm25Index(tmp_path / "bm25_index.json")
    store._write_lock = threading.RLock()
    monkeypatch.setattr(
        store,
        "_embed_texts",
        lambda texts: [
            [1.0, 0.0] if "attention" in text.lower() else [0.0, 1.0]
            for text in texts
        ],
    )
    paper = ParsedPaper(
        paper_id="integration-paper",
        title="Attention Is All You Need",
        filename="integration.pdf",
        abstract="Attention improves sequence modeling.",
    )

    try:
        store.index_paper(paper)
        results = store.hybrid_search("attention", k=3)
    finally:
        client.delete_collection(collection_name)

    assert results
    assert results[0]["paper_id"] == "integration-paper"
    assert results[0]["rank"] == 1
