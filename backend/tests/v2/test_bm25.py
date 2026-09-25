from app.v2.services.bm25 import Bm25StateIndex


def test_bm25_state_round_trip_and_sparse_vectors() -> None:
    index = Bm25StateIndex()
    index.upsert_document("paper-1", "retrieval augmented generation")
    index.upsert_document("paper-2", "graph retrieval systems")

    restored = Bm25StateIndex.from_payload(index.to_payload(), 1.5, 0.75)
    indices, values = restored.query_sparse_vector("retrieval")

    assert restored.validate(["paper-1", "paper-2"])
    assert indices
    assert len(indices) == len(values)
    assert values[0] > 0


def test_bm25_remove_document_updates_corpus() -> None:
    index = Bm25StateIndex()
    index.upsert_document("paper-1", "one two")
    index.upsert_document("paper-2", "two three")
    index.remove_document("paper-1")

    assert index.validate(["paper-2"])
    assert index.to_payload()["doc_count"] == 1

