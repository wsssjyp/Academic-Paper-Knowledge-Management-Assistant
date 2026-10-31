from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.store.memory import InMemoryStore

from app.api import profile
from app.auth import get_current_user
from app.db import get_session


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(profile.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="owner")
    app.dependency_overrides[get_session] = lambda: object()
    monkeypatch.setattr(profile.agent_service, "initialize", AsyncMock())
    monkeypatch.setattr(profile.agent_service.resources, "store", InMemoryStore())
    monkeypatch.setattr(profile, "_authority_context", AsyncMock(return_value=(None, "off")))
    monkeypatch.setattr(profile.conversation_repository, "get_thread", AsyncMock(
        side_effect=lambda session, tid, user_id: SimpleNamespace(id=tid) if tid in {"t1", "t2"} and user_id == "owner" else None,
    ))
    with TestClient(app) as value:
        yield value


def test_global_profile_reads_and_writes_without_empty_namespace(client):
    response = client.put("/api/v2/profile", json={"profile": {"directions": ["Global"]}, "scope": "global"})
    assert response.status_code == 200
    result = client.get("/api/v2/profile")
    assert result.status_code == 200
    assert result.json()["global_profile"]["directions"] == ["Global"]
    assert result.json()["thread_profile"] == {}
    assert result.json()["summary"] == {}
    assert client.get("/api/v2/profile/suggestions").json() == {"suggestions": []}


def test_thread_profiles_are_separate_and_bound_to_authorized_thread(client):
    for tid, value in [("t1", "RAG"), ("t2", "Vision")]:
        response = client.put("/api/v2/profile", json={"scope": "thread", "thread_id": tid, "profile": {"directions": [value]}})
        assert response.status_code == 200
    for tid, value in [("t1", "RAG"), ("t2", "Vision")]:
        assert client.get(f"/api/v2/profile?thread_id={tid}").json()["thread_profile"]["directions"] == [value]
    assert client.get("/api/v2/profile").json()["global_profile"] == {}
    assert client.get("/api/v2/profile?thread_id=other-user-thread").status_code == 404
    assert client.get("/api/v2/profile/suggestions?thread_id=other-user-thread").status_code == 404


@pytest.mark.parametrize("thread_id", [None, "", "  "])
def test_thread_write_requires_real_scope(client, thread_id):
    response = client.put("/api/v2/profile", json={"scope": "thread", "thread_id": thread_id, "profile": {}})
    assert response.status_code == 422


def test_suggestion_decisions_require_thread_and_ownership(client):
    for action in ["apply", "ignore"]:
        assert client.post(f"/api/v2/profile/suggestions/missing/{action}", json={}).status_code == 422
        assert client.post(f"/api/v2/profile/suggestions/missing/{action}", json={"thread_id": "not-owned"}).status_code == 404


def test_store_unavailable_is_not_reported_as_empty_or_saved(client, monkeypatch):
    monkeypatch.setattr(profile.agent_service.resources, "store", None)
    assert client.get("/api/v2/profile").status_code == 503
    assert client.put("/api/v2/profile", json={"scope": "global", "profile": {}}).status_code == 503
