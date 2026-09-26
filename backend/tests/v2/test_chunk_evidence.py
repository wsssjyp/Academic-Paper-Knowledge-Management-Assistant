from app.models.paper import ParsedPaper
from app.v2.services.vector_store import V2VectorStore


def test_chunk_records_include_stable_ids_and_page_metadata() -> None:
    paper = ParsedPaper(
        paper_id="2401.00001",
        title="Chunk Evidence",
        filename="paper.pdf",
        chunks=["first chunk", "second chunk"],
        chunk_metadata=[
            {"page_start": 1, "page_end": 2, "section": "Introduction"},
            {"page_start": 2, "page_end": 3, "section": "Method"},
        ],
    )

    records = V2VectorStore._chunk_records(paper)

    assert records[0]["chunk_id"] == "2401.00001:c0000"
    assert records[1]["chunk_id"] == "2401.00001:c0001"
    assert records[0]["page_start"] == 1
    assert records[1]["section"] == "Method"


def test_chunk_fusion_keeps_chunk_identity() -> None:
    dense = [
        {
            "paper_id": "paper-1",
            "chunk_id": "paper-1:c0000",
            "title": "Title",
            "content": "dense evidence",
        }
    ]
    sparse = [
        {
            "paper_id": "paper-1",
            "chunk_id": "paper-1:c0000",
            "title": "Title",
            "content": "sparse evidence",
        }
    ]

    results = V2VectorStore._reciprocal_rank_fusion(dense, sparse, 5)

    assert len(results) == 1
    assert results[0]["chunk_id"] == "paper-1:c0000"
    assert results[0]["content"] == "dense evidence"
