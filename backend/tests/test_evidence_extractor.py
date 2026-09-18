import pytest

from app.agent.gateway import ToolGateway
from app.agent.tools.base import BaseTool, ToolResult
from app.agent.tools.evidence import (
    Neo4jEvidenceExtractor,
    QdrantEvidenceExtractor,
)
from app.agent.tools.neo4j_tools import PaperGraphArgs
from app.agent.tools.qdrant_search import (
    QdrantHybridSearchArgs,
    QdrantHybridSearchTool,
)
from app.agent.tools.registry import ToolRegistry


def create_context(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)
    plan = agent_store.plans.create(turn.id)
    step = agent_store.steps.create(
        plan.id,
        "action-1",
        "qdrant_hybrid_search",
    )
    return run, step


class FakeVectorStore:
    def hybrid_search(self, query: str, k: int):
        return [
            {
                "paper_id": "paper-1",
                "title": "Retrieval paper",
                "abstract": "A dense and sparse retrieval result.",
                "rank": 1,
                "score": 0.75,
                "tags": {},
            }
        ][:k]


@pytest.mark.asyncio
async def test_qdrant_evidence_is_extracted_and_referenced(agent_store):
    tool = QdrantHybridSearchTool(FakeVectorStore())
    gateway = ToolGateway(agent_store, ToolRegistry([tool]))
    run, step = create_context(agent_store)

    outcome = await gateway.execute(
        run.id,
        step.id,
        "qdrant_hybrid_search",
        {"query": "retrieval", "k": 5},
    )

    assert outcome.status.value == "SUCCEEDED"
    evidence = agent_store.evidence.list_by_run(run.id)
    assert len(evidence) == 1
    assert evidence[0].source_type == "vector"
    assert evidence[0].paper_id == "paper-1"
    assert "Retrieval paper" in evidence[0].excerpt
    assert outcome.tool_call.evidence_refs_json == [evidence[0].id]


def test_qdrant_evidence_extractor_preserves_scores():
    result = ToolResult(
        data={
            "results": [
                {
                    "paper_id": "paper-1",
                    "title": "Title",
                    "abstract": "Abstract",
                    "score": 0.5,
                }
            ]
        }
    )

    drafts = QdrantEvidenceExtractor().extract(
        QdrantHybridSearchArgs(query="query"),
        result,
    )

    assert len(drafts) == 1
    assert drafts[0].score == 0.5
    assert drafts[0].chunk_id == "paper-1:summary"


def test_neo4j_evidence_extractor_builds_graph_path():
    result = ToolResult(
        data={
            "edges": [
                {
                    "type": "PROPOSES",
                    "source": {"paper_id": "paper-1", "title": "Paper"},
                    "target": {"name": "Method", "paper_count": 2},
                }
            ]
        }
    )

    drafts = Neo4jEvidenceExtractor().extract(
        PaperGraphArgs(paper_id="paper-1"),
        result,
    )

    assert len(drafts) == 1
    assert drafts[0].graph_path == [
        "Paper:paper-1",
        "PROPOSES",
        "Method:Method",
    ]
