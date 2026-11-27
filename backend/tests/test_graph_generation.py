from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sqlalchemy.dialects import postgresql

from app.services.graph_generation import active_generation, generation_query, publish_generation, write_generations
from app.services.graph_projection import replace_paper
from app.config import settings
from app.agent.tools.capabilities import ToolContext
from app.mcp_tools import business
from app.mcp_tools.arguments import ChunkSearchArgs
from app.services import graph_retrieval


def test_generations_preserve_legacy_and_only_change_schema_identifiers(monkeypatch):
    query = "CREATE CONSTRAINT research_paper_id FOR (p:ResearchPaper) REQUIRE p.id IS UNIQUE"
    assert generation_query(query, "legacy") == query
    assert generation_query(query, "g2") == (
        "CREATE CONSTRAINT research_paper_id_g_g2 FOR (p:ResearchPaper_g_g2) REQUIRE p.id IS UNIQUE"
    )
    with pytest.raises(ValueError):
        generation_query(query, "g2) MATCH (n)")
    monkeypatch.setattr(settings, "graph_read_generation", "g2")
    monkeypatch.setattr(settings, "graph_mirror_generation", "g2")
    assert write_generations() == ("g2",)


@pytest.mark.asyncio
async def test_write_and_delete_cover_both_generations_in_same_transaction():
    tx = AsyncMock()
    paper_id = "paper-1"
    await replace_paper(tx, paper_id, [], [], ("legacy", "staged"))
    queries = [call.args[0] for call in tx.run.await_args_list]
    assert len(queries) == 4
    assert all("ResearchPaper_g_staged" not in query for query in queries[:2])
    assert all("ResearchPaper_g_staged" in query for query in queries[2:])
    assert "ResearchClaim_g_staged" in queries[-1]

    tx.run.reset_mock()
    await replace_paper(tx, paper_id, None, [], ("legacy", "staged"))
    assert tx.run.await_count == 2
    assert "ResearchEvidence_g_staged" in tx.run.await_args.args[0]
    assert tx.run.await_args.kwargs == {"paper_id": paper_id}


@pytest.mark.asyncio
async def test_release_switch_requires_expected_pointer_and_keeps_previous(monkeypatch):
    monkeypatch.setattr(settings, "graph_rag_enabled", True)
    monkeypatch.setattr(settings, "graph_read_generation", "legacy")
    monkeypatch.setattr(settings, "graph_mirror_generation", "g2")
    session = AsyncMock()
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=1))
    await publish_generation(session, expected="legacy", target="g2")
    statement = session.execute.await_args.args[0].compile(dialect=postgresql.dialect())
    assert statement.params["active_generation"] == "g2"
    assert statement.params["previous_generation"] == "legacy"
    assert "active_generation = %(active_generation_1)s" in str(statement)
    assert statement.params["active_generation_1"] == "legacy"
    assert "graph_release.verified_sequence = app.graph_release.change_sequence" in str(statement)
    assert "NOT (EXISTS" in str(statement)

    release = SimpleNamespace(active_generation="g2", previous_generation="legacy")
    session.get.return_value = release
    assert await active_generation(session) == "g2"
    assert write_generations(release) == ("g2", "legacy")

    session.execute.return_value.scalar_one_or_none.return_value = None
    with pytest.raises(ValueError, match="active generation changed"):
        await publish_generation(session, expected="legacy", target="g2")


@pytest.mark.asyncio
async def test_chunk_search_uses_run_generation_after_cutover(monkeypatch):
    @asynccontextmanager
    async def session_scope():
        yield "sql"

    monkeypatch.setattr(settings, "graph_rag_enabled", True)
    monkeypatch.setattr(settings, "graph_read_generation", "g2")
    monkeypatch.setattr(business, "session_scope", session_scope)
    monkeypatch.setattr(business.vector_store, "hybrid_search", AsyncMock(return_value=[]))
    expand = AsyncMock(return_value=([], {"status": "no_seeds"}))
    monkeypatch.setattr(graph_retrieval, "expand_chunks", expand)
    result = await business._search_chunks(
        ChunkSearchArgs(query="BERT foundation"), ToolContext(research_graph_generation="legacy"),
    )
    expand.assert_awaited_once_with("sql", [], 8, generation="legacy", query="BERT foundation")
    assert result["graph_retrieval"]["generation"] == "legacy"
