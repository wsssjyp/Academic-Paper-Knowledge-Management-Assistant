import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.recommendation import RecommendationReport, RecommendationSource
from app.routers import recommendation_threads as recommendation_threads_router
from app.routers import research_profile as research_profile_router
from app.services.conversation_store import ConversationStore


@pytest.fixture
def store(tmp_path):
    conversation_store = ConversationStore(tmp_path / "recommendations.db")
    conversation_store.init_schema()
    return conversation_store


@pytest.fixture
def client(store, monkeypatch):
    async def fake_graph_init():
        return None

    def fake_vector_init():
        return None

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.init_schema",
        fake_graph_init,
    )
    monkeypatch.setattr(
        "app.services.vector_store.vector_store.init_collection",
        fake_vector_init,
    )
    monkeypatch.setattr(
        recommendation_threads_router,
        "conversation_store",
        store,
    )
    monkeypatch.setattr(
        research_profile_router,
        "conversation_store",
        store,
    )
    monkeypatch.setattr("app.main.conversation_store", store)
    with TestClient(app) as test_client:
        yield test_client


def make_source(paper_id: str = "p1") -> RecommendationSource:
    return RecommendationSource(
        paper_id=paper_id,
        title=f"Paper {paper_id}",
        rank=1,
        score=0.5,
        retrieval_context={"source": "qdrant"},
    )


def make_report(paper_id: str = "p1") -> RecommendationReport:
    return RecommendationReport(
        summary="实验建议摘要",
        experiments=[
            {
                "title": "实验",
                "objective": "目标",
                "rationale": "依据",
                "related_papers": [paper_id],
                "methods": ["Hybrid Retrieval"],
                "datasets": ["HotpotQA"],
                "evaluation": "F1",
            }
        ],
    )


def test_thread_crud_and_profile_update(client) -> None:
    created = client.post(
        "/api/recommendation-threads",
        json={"title": "Graph experiments"},
    )
    assert created.status_code == 201
    thread_id = created.json()["id"]

    listed = client.get("/api/recommendation-threads")
    assert listed.status_code == 200
    assert [thread["id"] for thread in listed.json()] == [thread_id]

    updated = client.patch(
        f"/api/recommendation-threads/{thread_id}",
        json={"title": "Updated"},
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "Updated"

    profile = client.patch(
        f"/api/recommendation-threads/{thread_id}/profile",
        json={"research_directions": ["GraphRAG"]},
    )
    assert profile.status_code == 200
    assert profile.json()["thread_profile"]["research_directions"] == ["GraphRAG"]

    detail = client.get(f"/api/recommendation-threads/{thread_id}")
    assert detail.status_code == 200
    assert detail.json()["thread"]["id"] == thread_id
    assert detail.json()["messages"] == []

    deleted = client.delete(f"/api/recommendation-threads/{thread_id}")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(f"/api/recommendation-threads/{thread_id}").status_code == 404


def test_message_success_and_retry_do_not_duplicate_assistant(
    client,
    monkeypatch,
) -> None:
    thread = client.post(
        "/api/recommendation-threads",
        json={"title": "新会话"},
    ).json()
    calls = {"retrieve": 0, "generate": 0}

    def fake_rewrite(query, memory=None, client=None):
        return "rewritten query"

    async def fake_retrieve(query, top_k):
        calls["retrieve"] += 1
        assert query == "rewritten query"
        assert top_k == 5
        return [make_source()]

    def fake_generate(
        query,
        sources,
        client=None,
        rewritten_query=None,
        history=None,
        memory=None,
    ):
        calls["generate"] += 1
        assert query == "分析 GraphRAG"
        assert rewritten_query == "rewritten query"
        assert sources[0].paper_id == "p1"
        return make_report()

    monkeypatch.setattr(
        "app.services.recommendation_workflow.rewrite_query",
        fake_rewrite,
    )
    monkeypatch.setattr(
        "app.services.recommendation_workflow.retrieve_sources",
        fake_retrieve,
    )
    monkeypatch.setattr(
        "app.services.recommendation_workflow.generate_recommendations",
        fake_generate,
    )

    response = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"content": "分析 GraphRAG", "top_k": 5},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["assistant_message"]["report"]["summary"] == "实验建议摘要"
    assert body["user_message"]["status"] == "completed"
    assert body["assistant_message"]["rewritten_query"] == "rewritten query"
    assert body["thread"]["title"] == "分析 GraphRAG"

    retried = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"retry_message_id": body["user_message"]["id"]},
    )

    assert retried.status_code == 200
    assert retried.json()["assistant_message"]["id"] == body["assistant_message"]["id"]
    assert calls == {"retrieve": 1, "generate": 1}


def test_assistant_unique_conflict_returns_existing_reply(
    client,
    store,
    monkeypatch,
) -> None:
    thread = client.post(
        "/api/recommendation-threads",
        json={"title": "Concurrent retry"},
    ).json()
    original_create = store.create_message
    conflict = {"raised": False}

    def racing_create(*args, **kwargs):
        if kwargs.get("role") == "assistant" and not conflict["raised"]:
            assistant = original_create(*args, **kwargs)
            conflict["raised"] = True
            raise sqlite3.IntegrityError(
                "UNIQUE constraint failed: messages.reply_to_message_id"
            )
        return original_create(*args, **kwargs)

    def fake_rewrite(query, memory=None, client=None):
        return "rewritten concurrent query"

    async def fake_retrieve(query, top_k):
        return [make_source()]

    def fake_generate(query, sources, **kwargs):
        return make_report()

    monkeypatch.setattr(store, "create_message", racing_create)
    monkeypatch.setattr(
        "app.services.recommendation_workflow.rewrite_query",
        fake_rewrite,
    )
    monkeypatch.setattr(
        "app.services.recommendation_workflow.retrieve_sources",
        fake_retrieve,
    )
    monkeypatch.setattr(
        "app.services.recommendation_workflow.generate_recommendations",
        fake_generate,
    )

    response = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"content": "并发重试"},
    )

    assert response.status_code == 200
    body = response.json()
    assert conflict["raised"] is True
    assert body["user_message"]["status"] == "completed"
    assert body["assistant_message"]["report"]["summary"] == "实验建议摘要"
    assert body["sources"][0]["paper_id"] == "p1"
    assert (
        store.get_assistant_reply(body["user_message"]["id"]).id
        == body["assistant_message"]["id"]
    )


def test_message_failures_return_failed_turn_and_retry(
    client,
    monkeypatch,
) -> None:
    thread = client.post(
        "/api/recommendation-threads",
        json={"title": "Retry"},
    ).json()
    fail_generation = {"value": True}

    async def fake_retrieve(query, top_k):
        return [make_source()]

    def fake_generate(query, sources, **kwargs):
        if fail_generation["value"]:
            raise RuntimeError("model down")
        return make_report()

    monkeypatch.setattr(
        "app.services.recommendation_workflow.retrieve_sources",
        fake_retrieve,
    )
    monkeypatch.setattr(
        "app.services.recommendation_workflow.generate_recommendations",
        fake_generate,
    )

    failed = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"content": "失败后重试"},
    )

    assert failed.status_code == 200
    failed_body = failed.json()
    assert failed_body["assistant_message"] is None
    assert failed_body["user_message"]["status"] == "failed"
    assert "Recommendation generation failed" in failed_body["error"]

    fail_generation["value"] = False
    retried = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"retry_message_id": failed_body["user_message"]["id"]},
    )

    assert retried.status_code == 200
    retried_body = retried.json()
    assert retried_body["user_message"]["id"] == failed_body["user_message"]["id"]
    assert retried_body["assistant_message"] is not None
    assert retried_body["user_message"]["status"] == "completed"


def test_message_without_sources_returns_failed_turn(
    client,
    monkeypatch,
) -> None:
    thread = client.post(
        "/api/recommendation-threads",
        json={"title": "No sources"},
    ).json()

    async def fake_retrieve(query, top_k):
        return []

    monkeypatch.setattr(
        "app.services.recommendation_workflow.retrieve_sources",
        fake_retrieve,
    )

    response = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"content": "没有来源"},
    )

    assert response.status_code == 200
    assert response.json()["assistant_message"] is None
    assert response.json()["user_message"]["status"] == "failed"
    assert response.json()["error"].startswith("No relevant papers found")


def test_missing_thread_or_retry_message_returns_404(client) -> None:
    missing = client.post(
        "/api/recommendation-threads/missing/messages",
        json={"content": "question"},
    )
    assert missing.status_code == 404

    thread = client.post(
        "/api/recommendation-threads",
        json={"title": "Missing retry"},
    ).json()
    retry = client.post(
        f"/api/recommendation-threads/{thread['id']}/messages",
        json={"retry_message_id": "missing"},
    )
    assert retry.status_code == 404
