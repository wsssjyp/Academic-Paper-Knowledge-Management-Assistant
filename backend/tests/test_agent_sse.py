import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.agent import RunStatus
from app.repositories.agent import AgentStore
from app.routers import agent as agent_router


@pytest.fixture
def sse_store(tmp_path, monkeypatch):
    store = AgentStore(tmp_path / "agent-sse.db")
    store.init_schema()
    monkeypatch.setattr(agent_router, "agent_store", store)
    return store


def test_agent_sse_replays_events_and_supports_last_event_id(
    sse_store,
):
    conversation = sse_store.conversations.create()
    turn = sse_store.turns.create(conversation.id, "user")
    job = sse_store.jobs.create(conversation.id, turn.id)
    run = sse_store.runs.create(job.id, turn.id)
    sse_store.events.append(run.id, "run.created", {"step": 1})
    sse_store.events.append(run.id, "step.started", {"step": 2})
    sse_store.runs.transition(
        run.id,
        RunStatus.SUCCEEDED,
        event_type="run.succeeded",
        event_payload={"ok": True},
    )

    with TestClient(app) as client:
        response = client.get(f"/api/agent/runs/{run.id}/events")
        assert response.status_code == 200
        assert "event: run.created" in response.text
        assert "event: run.succeeded" in response.text

        replay = client.get(
            f"/api/agent/runs/{run.id}/events",
            headers={"Last-Event-ID": "1"},
        )
        assert "event: run.created" not in replay.text
        assert "event: step.started" in replay.text
