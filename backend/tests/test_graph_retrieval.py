from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import graph_retrieval


@pytest.mark.asyncio
async def test_graph_candidate_requires_current_paper_and_matching_text(monkeypatch):
    graph = AsyncMock()
    graph.execute_query.return_value = ([
        dict(seed="a", peer="deleted", kind="method", name="bert"),
        dict(seed="a", peer="b", kind="method", name="bert"),
    ], None, None)

    @asynccontextmanager
    async def connect():
        yield graph

    monkeypatch.setattr(graph_retrieval, "driver", connect)
    monkeypatch.setattr(graph_retrieval, "chunk_to_dict", vars)
    session = AsyncMock()
    session.scalars.side_effect = [
        [SimpleNamespace(paper_id=key, title=key, proposed_methods=["BERT"],
                         directions=[], datasets=[]) for key in ("a", "b")],
        [SimpleNamespace(chunk_id="bad", paper_id="b", content="Roberta"),
         SimpleNamespace(chunk_id="good", paper_id="b", content="We use BERT.")],
    ]
    baseline = [dict(paper_id="a", chunk_id="a0", content="We use BERT.")]
    rows, coverage = await graph_retrieval.expand_chunks(session, baseline, 2)
    assert [row["chunk_id"] for row in rows] == ["a0", "good"]
    assert [path["paper_id"] for path in coverage["shared_tags"]] == ["b"]


@pytest.mark.asyncio
async def test_graph_timeout_preserves_baseline(monkeypatch):
    @asynccontextmanager
    async def connect():
        raise TimeoutError
        yield

    monkeypatch.setattr(graph_retrieval, "driver", connect)
    baseline = [dict(paper_id="a", chunk_id="a0")]
    session = AsyncMock()
    rows, coverage = await graph_retrieval.expand_chunks(session, baseline, 2)
    assert rows == baseline
    assert coverage == {"status": "graph_unavailable"}
    session.scalars.assert_not_called()


def test_fusion_deduplicates_and_retains_best_hybrid_hit():
    baseline = [dict(paper_id="a", chunk_id=f"a{i}") for i in range(4)]
    graph = [dict(paper_id="b", chunk_id="b1"), baseline[2], baseline[2]]
    rows = graph_retrieval.fuse_chunks(baseline, graph, 4)
    ids = [row["chunk_id"] for row in rows]
    assert ids[0] == "a0"
    assert "b1" in ids
    assert len(set(ids)) == len(ids) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("matched,found", [("bert", True), ("stale-alias", False)])
async def test_entity_entry_can_recover_when_vector_search_has_no_seed(monkeypatch, matched, found):
    from app.services import graph_lineage

    quote = "FastBERT is based on BERT for text classification."
    chunk = SimpleNamespace(paper_id="a", chunk_id="proof", chunk_index=0,
                            content=quote, metadata_json={"parsing_revision": "r1"})
    paper = SimpleNamespace(paper_id="a", title="A", proposed_methods=[], directions=[], datasets=[],
                            method_improvements=[], research_relations=[{
                                "predicate": "BASED_ON", "subject": {"name": "FastBERT", "mention": "FastBERT"},
                                "object": {"name": "BERT", "mention": "BERT"},
                                "evidence": {"quote": quote, "chunk_index": 0},
                            }])
    claim_id = next(iter(graph_lineage.verified_claims(paper, [chunk])))
    graph = AsyncMock()
    graph.execute_query.side_effect = [([
        dict(claim_id=claim_id, chunk_id="proof", paper_id="a", matched=matched),
    ], None, None), ([], None, None), ([], None, None)]
    @asynccontextmanager
    async def connect():
        yield graph
    monkeypatch.setattr(graph_retrieval, "driver", connect)
    monkeypatch.setattr(graph_lineage, "chunk_to_dict", vars)
    session = AsyncMock()
    session.scalars.side_effect = [[paper], [chunk], []]
    rows, coverage = await graph_retrieval.expand_chunks(session, [], 4, query="FastBERT 基于什么模型？")
    assert [row["chunk_id"] for row in rows] == (["proof"] if found else [])
    if found:
        assert coverage["claims"][0]["predicate"] == "BASED_ON"
    else:
        assert coverage["claims"] == []


def test_candidate_relevance_prefers_answer_content_to_first_tag_mention():
    assert graph_retrieval.relevance("BERT is based on an encoder architecture.", "BERT encoder architecture") > graph_retrieval.relevance(
        "BERT appears in related work.", "BERT encoder architecture")


@pytest.mark.asyncio
async def test_entity_entry_returns_only_fully_cited_two_hop_paths(monkeypatch):
    from app.services import graph_lineage
    def record(paper_id, subject, target):
        quote = f"{subject} is based on {target} for classification."
        chunk = SimpleNamespace(paper_id=paper_id, chunk_id=paper_id, chunk_index=0,
                                content=quote, metadata_json={})
        paper = SimpleNamespace(paper_id=paper_id, title=paper_id, method_improvements=[],
                                research_relations=[dict(predicate="BASED_ON", subject=dict(name=subject, mention=subject),
                                                         object=dict(name=target, mention=target),
                                                         evidence=dict(quote=quote, chunk_index=0))])
        claim_id = next(iter(graph_lineage.verified_claims(paper, [chunk])))
        return paper, chunk, dict(paper_id=paper_id, chunk_id=paper_id, claim_id=claim_id, matched="fastbert")
    first, first_chunk, first_row = record("a", "FastBERT", "BERT")
    second, second_chunk, second_row = record("b", "BERT", "Transformer")
    graph = AsyncMock()
    graph.execute_query.side_effect = [([first_row], None, None), ([], None, None), ([second_row], None, None)]
    @asynccontextmanager
    async def connect():
        yield graph
    monkeypatch.setattr(graph_retrieval, "driver", connect)
    monkeypatch.setattr(graph_lineage, "chunk_to_dict", vars)
    session = AsyncMock()
    session.scalars.side_effect = [[first], [first_chunk], [second], [second_chunk], []]
    rows, coverage = await graph_retrieval.expand_chunks(session, [], 2, query="FastBERT 基于什么方法？")
    assert {row["chunk_id"] for row in rows} == {"a", "b"}
    assert len(coverage["paths"]) == 1
    assert coverage["paths"][0]["predicates"] == ["BASED_ON", "BASED_ON"]
    assert coverage["paths"][0]["implies_transitive_superiority"] is False


@pytest.mark.asyncio
async def test_ordinary_fact_queries_do_not_pay_for_graph_expansion(monkeypatch):
    from app.mcp_tools import business
    from app.agent.tools.capabilities import ToolContext
    from app.mcp_tools.arguments import ChunkSearchArgs
    @asynccontextmanager
    async def scope():
        yield "db"
    monkeypatch.setattr(graph_retrieval.settings, "graph_rag_mode", "on")
    monkeypatch.setattr(business, "session_scope", scope)
    monkeypatch.setattr(business.vector_store, "hybrid_search", AsyncMock(return_value=[]))
    expand = AsyncMock()
    monkeypatch.setattr(graph_retrieval, "expand_chunks", expand)
    result = await business._search_chunks(ChunkSearchArgs(query="这篇论文的作者是谁？"), ToolContext())
    expand.assert_not_awaited()
    assert result["chunks"] == []
