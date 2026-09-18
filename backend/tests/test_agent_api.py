import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.agent import ApprovalStatus, ControlCode, RunStatus
from app.repositories.agent import AgentStore
from app.routers import agent as agent_router
from app.services.agent_worker import agent_worker


@pytest.fixture
def api_store(tmp_path, monkeypatch):
    store = AgentStore(tmp_path / "agent-api.db")
    store.init_schema()
    monkeypatch.setattr(agent_router, "agent_store", store)
    queued: list[str] = []
    monkeypatch.setattr(
        agent_worker,
        "enqueue_run",
        lambda run_id: queued.append(run_id),
    )
    yield store, queued


def create_run_records(store: AgentStore, status: RunStatus = RunStatus.RUNNING):
    conversation = store.conversations.create()
    turn = store.turns.create(conversation.id, "user", content="test goal")
    job = store.jobs.create(conversation.id, turn.id)
    run = store.runs.create(job.id, turn.id, mode="fixed")
    if status != RunStatus.RUNNING:
        store.runs.transition(run.id, status)
        run = store.runs.get(run.id)
    return conversation, turn, job, run


def test_agent_run_api_create_get_cancel_and_retry(api_store):
    store, queued = api_store
    with TestClient(app) as client:
        created = client.post(
            "/api/agent/runs",
            json={"goal": "Find a retrieval experiment", "mode": "fixed"},
        )
        assert created.status_code == 200
        detail = created.json()
        run_id = detail["run"]["id"]
        assert detail["run"]["status"] == "RUNNING"
        assert queued == [run_id]

        loaded = client.get(f"/api/agent/runs/{run_id}")
        assert loaded.status_code == 200
        assert loaded.json()["run"]["id"] == run_id

        cancelled = client.post(f"/api/agent/runs/{run_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["run"]["status"] == "CANCELLED"

        retry_source = store.runs.get(run_id)
        retried = client.post(f"/api/agent/runs/{run_id}/retry")
        assert retried.status_code == 200
        assert retried.json()["run"]["id"] != run_id
        assert retried.json()["run"]["root_turn_id"] == retry_source.root_turn_id


def test_agent_run_api_resume_and_approval(api_store, monkeypatch):
    store, queued = api_store
    _, _, _, waiting = create_run_records(store, RunStatus.WAITING_FOR_INPUT)
    _, _, _, approval_run = create_run_records(store)
    plan = store.plans.create(approval_run.root_turn_id)
    step = store.steps.create(
        plan.id,
        "action-approval",
        "create_graph_relation",
    )
    tool_call = store.tool_calls.create(
        approval_run.id,
        step.id,
        step.action_id,
        step.tool_name,
    )
    approval = store.approvals.create(approval_run.id, tool_call.id)

    class FakeGateway:
        async def decide_approval(self, approval_id, **kwargs):
            assert approval_id == approval.id
            return None

    monkeypatch.setattr(agent_router.agent_orchestrator, "gateway", FakeGateway())

    with TestClient(app) as client:
        resumed = client.post(f"/api/agent/runs/{waiting.id}/resume")
        assert resumed.status_code == 200
        assert waiting.id in queued

        decided = client.post(
            f"/api/agent/runs/{approval_run.id}/approvals/{approval.id}",
            json={"approved": True, "reason": "reviewed"},
        )
        assert decided.status_code == 200
        assert approval_run.id in queued
