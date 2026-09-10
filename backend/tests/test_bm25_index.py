import json

from app.services.bm25_index import Bm25Index, tokenize


def test_tokenize_lowercases_and_splits_punctuation() -> None:
    assert tokenize("Attention Is All You Need!") == [
        "attention",
        "is",
        "all",
        "you",
        "need",
    ]


def test_upsert_remove_and_rebuild_document_frequency(tmp_path) -> None:
    index = Bm25Index(tmp_path / "bm25.json")

    index.upsert_document("p1", "attention attention transformer")
    index.upsert_document("p2", "attention diffusion")

    assert index.doc_count == 2
    assert index.document_frequency("attention") == 2
    assert index.document_frequency("transformer") == 1

    index.remove_document("p1")

    assert index.doc_count == 1
    assert index.document_frequency("attention") == 1
    assert index.document_frequency("transformer") == 0

    index.rebuild({"p3": "graph neural network"})

    assert index.doc_count == 1
    assert index.document_frequency("graph") == 1
    assert index.document_frequency("attention") == 0


def test_sparse_vectors_share_stable_token_ids(tmp_path) -> None:
    index = Bm25Index(tmp_path / "bm25.json")
    index.upsert_document("p1", "attention mechanism")

    doc_indices, doc_values = index.document_sparse_vector("attention mechanism")
    query_indices, query_values = index.query_sparse_vector("attention")

    assert len(doc_indices) == 2
    assert all(value > 0 for value in doc_values)
    assert query_indices == [doc_indices[0]]
    assert query_values == [1.0]


def test_atomic_save_writes_valid_json_without_temp_files(tmp_path) -> None:
    path = tmp_path / "bm25.json"
    index = Bm25Index(path)

    index.upsert_document("p1", "attention")

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["doc_count"] == 1
    assert payload["chunks"]["p1"]["tokens"] == ["attention"]
    assert list(tmp_path.glob("*.tmp")) == []


def test_invalid_json_resets_to_empty_stats(tmp_path) -> None:
    path = tmp_path / "bm25.json"
    path.write_text("{not json", encoding="utf-8")

    index = Bm25Index(path)

    assert index.doc_count == 0
    assert index.document_frequency("attention") == 0


def test_validate_compares_chunk_ids(tmp_path) -> None:
    index = Bm25Index(tmp_path / "bm25.json")
    index.upsert_document("p1", "attention")

    assert index.validate(["p1"])
    assert not index.validate(["p1", "p2"])
