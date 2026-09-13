import pytest
from fastapi.testclient import TestClient

from app.main import app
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
        research_profile_router,
        "conversation_store",
        store,
    )
    monkeypatch.setattr("app.main.conversation_store", store)
    with TestClient(app) as test_client:
        yield test_client


def test_profile_edit_reset_and_suggestions(client, store) -> None:
    initial = client.get("/api/research-profile")
    assert initial.status_code == 200
    assert initial.json()["research_directions"] == []

    updated = client.patch(
        "/api/research-profile",
        json={"research_directions": ["RAG"]},
    )
    assert updated.status_code == 200
    assert updated.json()["field_sources"]["research_directions"] == "manual"

    apply_suggestion = store.create_profile_suggestion(
        field_key="research_directions",
        value=["GraphRAG"],
    )
    applied = client.post(
        f"/api/research-profile/suggestions/{apply_suggestion.id}/apply"
    )
    assert applied.status_code == 200
    assert applied.json()["status"] == "applied"
    profile = client.get("/api/research-profile").json()
    assert profile["research_directions"] == ["RAG", "GraphRAG"]
    assert profile["field_sources"]["research_directions"] == "manual+auto"

    ignored_suggestion = store.create_profile_suggestion(
        field_key="resources",
        value=["A100"],
    )
    ignored = client.post(
        f"/api/research-profile/suggestions/{ignored_suggestion.id}/ignore"
    )
    assert ignored.status_code == 200
    assert ignored.json()["status"] == "ignored"
    assert client.get("/api/research-profile/suggestions").json() == []

    reset = client.post("/api/research-profile/reset")
    assert reset.status_code == 200
    assert reset.json()["research_directions"] == []
    assert reset.json()["field_sources"] == {}


def test_profile_suggestion_not_found_and_invalid_status(client) -> None:
    missing = client.post(
        "/api/research-profile/suggestions/missing/apply"
    )
    assert missing.status_code == 404
    invalid = client.get(
        "/api/research-profile/suggestions",
        params={"status": "unknown"},
    )
    assert invalid.status_code == 422
