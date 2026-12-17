from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.mcp_tools import business
from app.mcp_tools.arguments import ChunkSearchArgs
from app.services.graph_shadow import GraphShadow, Sample


@pytest.mark.asyncio
async def test_shadow_search_returns_baseline_without_graph_data(monkeypatch):
    @asynccontextmanager
    async def session_scope():
        yield "sql"

    rows = [{"paper_id": "paper-a", "chunk_id": "chunk-a", "content": "original"}]
    submit = Mock()
    monkeypatch.setattr(settings, "graph_rag_mode", "shadow")
    monkeypatch.setattr(business, "session_scope", session_scope)
    monkeypatch.setattr(business.vector_store, "hybrid_search", AsyncMock(return_value=rows))
    result = await business._search_chunks(
        ChunkSearchArgs(query="BERT foundation"), ToolContext(
            run_id="run", research_graph_generation="g2", submit_graph_shadow=submit,
        ),
    )
    assert result["chunks"] == rows
    assert [item["id"] for item in result["evidence"]] == ["chunk-a"]
    assert "graph_retrieval" not in result
    submit.assert_called_once_with("run", "g2", 8, rows, query="BERT foundation")


def test_shadow_queue_is_bounded_and_stores_only_ids(monkeypatch):
    monkeypatch.setattr(settings, "graph_shadow_sample_rate", 1)
    queue = GraphShadow(queue_size=1)
    rows = [{"paper_id": "p", "chunk_id": "c", "content": "do not queue this"}]
    queue.submit("run", "g2", 3, rows)
    queue.submit("other", "g2", 3, rows)
    assert queue.dropped == 1
    assert queue.queue.get_nowait() == Sample("g2", 3, (("p", "c"),))
    monkeypatch.setattr(settings, "graph_shadow_sample_rate", 0)
    queue.submit("run", "g2", 3, rows)
    assert queue.queue.empty()
