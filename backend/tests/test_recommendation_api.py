import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.recommendation import RecommendationReport
from app.routers import recommendations as recommendations_router
from app.services.graph_store import graph_store
from app.services.vector_store import vector_store


@pytest.fixture
def client(monkeypatch):
    async def fake_init_schema():
        return None

    def fake_init_collection():
        return None

    monkeypatch.setattr("app.services.graph_store.graph_store.init_schema", fake_init_schema)
    monkeypatch.setattr(
        "app.services.vector_store.vector_store.init_collection", fake_init_collection
    )
    with TestClient(app) as test_client:
        yield test_client


def test_recommendation_pipeline_returns_sources_and_report(client, monkeypatch) -> None:
    hybrid_results = [
        {
            "paper_id": "1706.03762",
            "title": "Attention Is All You Need",
            "abstract": "We propose the Transformer.",
            "rank": 1,
            "score": 0.032,
        }
    ]

    def fake_hybrid_context(query, k):
        assert query == "高效序列建模"
        assert k == 5
        return hybrid_results

    async def fake_research_context(paper_id):
        return {
            "paper": {"paper_id": paper_id, "title": "Attention Is All You Need"},
            "edges": [
                {
                    "type": "PROPOSES",
                    "source": {"paper_id": paper_id},
                    "target": {"name": "Transformer"},
                }
            ],
            "nodes": [{"name": "Transformer"}],
        }

    def fake_generate(query, sources):
        assert query == "高效序列建模"
        assert sources[0].paper_id == "1706.03762"
        assert sources[0].context["edges"][0]["type"] == "PROPOSES"
        return RecommendationReport(
            summary="围绕 Transformer 开展实验。",
            experiments=[
                {
                    "title": "效率实验",
                    "objective": "验证注意力效率。",
                    "rationale": "来源论文提出 Transformer。",
                    "related_papers": ["1706.03762"],
                    "methods": ["Transformer"],
                    "datasets": ["WMT14"],
                    "evaluation": "比较 BLEU 和延迟。",
                }
            ],
            risks=["资源不足。"],
            next_steps=["先复现基线。"],
        )

    monkeypatch.setattr(vector_store, "hybrid_search", fake_hybrid_context)
    monkeypatch.setattr(graph_store, "get_research_context", fake_research_context)
    monkeypatch.setattr(
        recommendations_router, "generate_recommendations", fake_generate
    )

    response = client.post(
        "/api/recommendations",
        json={"query": "高效序列建模", "top_k": 5},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "高效序列建模"
    assert body["sources"][0]["paper_id"] == "1706.03762"
    assert body["sources"][0]["abstract"] == "We propose the Transformer."
    assert body["sources"][0]["graph_context_available"] is True
    assert body["sources"][0]["retrieval_context"]["source"] == "qdrant"
    assert body["sources"][0]["context"]["edges"][0]["type"] == "PROPOSES"
    assert body["report"]["experiments"][0]["title"] == "效率实验"


def test_recommendation_falls_back_to_qdrant_without_graph_context(
    client, monkeypatch
) -> None:
    hybrid_results = [
        {
            "paper_id": "p1",
            "title": "Efficient Attention",
            "abstract": "A faster attention variant.",
            "rank": 1,
            "score": 0.02,
        }
    ]

    def fake_hybrid_search(query, k):
        return hybrid_results

    async def fake_research_context(_paper_id):
        return {"paper": None, "edges": [], "nodes": []}

    def fake_generate(query, sources):
        source = sources[0]
        assert source.graph_context_available is False
        assert source.abstract == "A faster attention variant."
        assert source.context == {
            "paper": {
                "paper_id": "p1",
                "title": "Efficient Attention",
                "abstract": "A faster attention variant.",
            },
            "edges": [],
            "nodes": [],
        }
        return RecommendationReport(
            summary="使用纯向量上下文生成建议。",
            experiments=[],
            risks=[],
            next_steps=[],
        )

    monkeypatch.setattr(vector_store, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(graph_store, "get_research_context", fake_research_context)
    monkeypatch.setattr(
        recommendations_router, "generate_recommendations", fake_generate
    )

    response = client.post(
        "/api/recommendations",
        json={"query": "高效注意力", "top_k": 5},
    )

    assert response.status_code == 200
    source = response.json()["sources"][0]
    assert source["graph_context_available"] is False
    assert source["abstract"] == "A faster attention variant."
    assert source["context"]["paper"]["paper_id"] == "p1"


def test_recommendation_returns_404_when_no_papers(client, monkeypatch) -> None:
    def fake_hybrid_context(query, k):
        return []

    monkeypatch.setattr(vector_store, "hybrid_search", fake_hybrid_context)

    response = client.post(
        "/api/recommendations",
        json={"query": "高效序列建模", "top_k": 5},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == (
        "No relevant papers found. Upload papers before requesting recommendations."
    )
