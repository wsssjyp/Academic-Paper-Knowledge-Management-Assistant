"""Structured source remains intact across persistence, hybrid fusion and MCP."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.paper import ParsedPaper
from app.repositories.paper import chunk_to_dict
from app.services.vector_store import VectorStore
from app.services.semantic_chunking import serialize_evidence
from app.mcp_tools.business import _chunk_evidence


def structured_paper():
    metadata = {
        "doc_id": "paper", "chunk_id": "paper:revision:c0000",
        "parsing_revision": "revision", "chapter_id": "chapter",
        "chapter_path": ["Method", "Architecture"], "section": "Method > Architecture",
        "content_type": "table", "table_id": "table-1", "image_id": None,
        "context_prefix": "该片段包含方法结果表。", "processing_status": "contextualized",
        "previous_chunk_id": None, "next_chunk_id": "paper:revision:c0001",
        "page_start": None, "page_end": None,
    }
    return ParsedPaper(paper_id="paper", title="Title", filename="paper.pdf",
                       chunks=["Original table values: 42."], chunk_metadata=[metadata])


def test_hybrid_payload_and_mcp_keep_original_and_full_evidence():
    paper = structured_paper()
    record = VectorStore._chunk_records(paper)[0]
    text = serialize_evidence(paper.chunks[0], paper.chunk_metadata[0])
    assert record["text"] == text
    payload = VectorStore._chunk_payload(paper, record)
    assert payload["content"] == paper.chunks[0]
    assert payload["text"] == text
    result = VectorStore._to_result(SimpleNamespace(payload=payload, id="point"))
    fused = VectorStore._reciprocal_rank_fusion([result], [result], 1)[0]
    assert fused["chunk_id"] == "paper:revision:c0000"
    assert fused["chapter_path"] == ["Method", "Architecture"]
    assert fused["metadata"]["table_id"] == "table-1"
    evidence = _chunk_evidence(fused)
    assert evidence["snippet"] == text
    assert evidence["metadata"]["processing_status"] == "contextualized"


def test_database_read_uses_same_evidence_and_adjacency():
    paper = structured_paper()
    metadata = paper.chunk_metadata[0]
    row = SimpleNamespace(chunk_id=metadata["chunk_id"], paper_id=paper.paper_id,
                          chunk_index=0, content=paper.chunks[0], page_start=None,
                          page_end=None, section=metadata["section"], previous_chunk_id=None,
                          next_chunk_id=metadata["next_chunk_id"], metadata_json=metadata,
                          created_at=None)
    item = chunk_to_dict(row)
    assert item["content"] == paper.chunks[0]
    assert item["chapter_id"] == "chapter"
    assert item["next_chunk_id"] == metadata["next_chunk_id"]
    assert _chunk_evidence(item)["snippet"] == serialize_evidence(row.content, metadata)


def test_contextual_index_rejects_missing_prefix_instead_of_indexing_raw_text():
    paper = structured_paper()
    paper.chunk_metadata[0].pop("context_prefix")
    with pytest.raises(ValueError, match="metadata/context"):
        VectorStore._chunk_records(paper)


def test_no_evidence_truncation_at_legacy_4000_char_boundary():
    paper = structured_paper()
    paper.chunks = ["x" * 5000]
    record = VectorStore._chunk_records(paper)[0]
    result = VectorStore._chunk_payload(paper, record)
    assert _chunk_evidence(result)["snippet"].endswith("x" * 5000)


@pytest.mark.asyncio
async def test_index_commits_before_embedding_and_vector_calls(monkeypatch):
    from app.services import vector_store as module
    session = SimpleNamespace(commit=AsyncMock())
    store = object.__new__(VectorStore)
    store._collection = "test"
    def assert_committed():
        assert session.commit.await_count > 0
    async def embed(texts):
        assert_committed()
        return [[1.0] for _ in texts]
    store._embed_texts = embed
    store.delete_paper = AsyncMock()
    store._refresh_all_sparse_vectors = AsyncMock()
    bm25 = SimpleNamespace(document_sparse_vector=lambda text: ([1], [1.0]))
    monkeypatch.setattr(module.postgres_bm25_repository, "upsert_documents", AsyncMock())
    monkeypatch.setattr(module.postgres_bm25_repository, "load", AsyncMock(return_value=bm25))
    store._client = SimpleNamespace(collection_exists=lambda collection: True,
                                   upsert=lambda **kwargs: assert_committed())
    await store.index_paper(session, structured_paper())
    assert session.commit.await_count == 2

@pytest.mark.asyncio
async def test_mcp_read_handler_and_contract_preserve_structured_evidence(monkeypatch):
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone
    from app.agent.tools.capabilities import ToolContext
    from app.mcp_tools import business
    from app.mcp_tools.arguments import ChunkIdArgs
    from app.mcp_tools.server import checked_output
    paper = structured_paper()
    metadata = paper.chunk_metadata[0]
    row = SimpleNamespace(chunk_id=metadata["chunk_id"], paper_id=paper.paper_id,
                          chunk_index=0, content=paper.chunks[0], page_start=None,
                          page_end=None, section=metadata["section"], previous_chunk_id=None,
                          next_chunk_id=metadata["next_chunk_id"], metadata_json=metadata,
                          created_at=datetime.now(timezone.utc))
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr(business, "session_scope", scope)
    monkeypatch.setattr(business.paper_repository, "get_chunk", AsyncMock(return_value=row))
    output = await business._read_chunk(ChunkIdArgs(chunk_id=row.chunk_id), ToolContext())
    checked = checked_output("read_chunk", output, "operation")
    assert checked["chunk"]["metadata"] == metadata
    assert checked["evidence"][0]["snippet"] == serialize_evidence(row.content, metadata)
    assert isinstance(checked["chunk"]["created_at"], str)
