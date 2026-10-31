"""HTTP conflict mapping without initializing models, MCP or databases."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import runs
from app.agent.state.definitions import RunTransitionConflict


@pytest.mark.asyncio
@pytest.mark.parametrize("action,payload", [
    ("cancel", None),
    ("resume", {"type": "approval", "approved": True,
                "interrupt_id": "interrupt", "checkpoint_id": "checkpoint"}),
])
async def test_illegal_lifecycle_transition_returns_409(monkeypatch, action, payload):
    application = FastAPI()
    application.include_router(runs.router)
    application.dependency_overrides[runs.get_session] = lambda: SimpleNamespace()
    application.dependency_overrides[runs.get_current_user] = lambda: SimpleNamespace(id="owner")
    manager = SimpleNamespace(**{
        action: AsyncMock(side_effect=RunTransitionConflict("Lifecycle guard rejected"))})
    monkeypatch.setattr(runs.agent_service, "initialize", AsyncMock())
    monkeypatch.setattr(runs.agent_service, "run_manager", manager)
    monkeypatch.setattr(runs.settings, "accept_new_runs", True)
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user",
                        AsyncMock(return_value=SimpleNamespace(id="run", user_id="owner")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),
                                base_url="http://test") as client:
        response = await client.post(f"/api/v2/runs/run/{action}", json=payload)
    assert response.status_code == 409
    assert response.json() == {"detail": "Lifecycle guard rejected"}
    getattr(manager, action).assert_awaited_once()
