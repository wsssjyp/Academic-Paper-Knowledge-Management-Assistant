"""Offline authorization regression: deterministic compile never skips durable grants."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.workspace_execution import CompilationRequest, create_compilation
from app.workspaces import compilation


@pytest.mark.asyncio
async def test_api_rejects_missing_confirmation_before_initialization(monkeypatch):
    from app.api import workspace_execution
    initialize = AsyncMock()
    monkeypatch.setattr(workspace_execution.agent_service, "initialize", initialize)
    request = CompilationRequest(draft_revision=0, main_file="main.tex", idempotency_key="key")
    with pytest.raises(HTTPException) as error:
        await create_compilation("p", request, SimpleNamespace(id="u"))
    assert error.value.status_code == 403
    initialize.assert_not_awaited()
    with pytest.raises(ValidationError):
        CompilationRequest(draft_revision=0, main_file="main.tex", idempotency_key="key", confirmed="true")


@pytest.mark.asyncio
async def test_service_rejects_unconfirmed_before_reading_draft(monkeypatch):
    from app.workspaces.drafts import draft_service
    monkeypatch.setattr(compilation.settings, "sandbox_enabled", True)
    monkeypatch.setattr(compilation.settings, "accept_new_runs", True)
    read = AsyncMock()
    monkeypatch.setattr(draft_service, "get_revision", read)
    with pytest.raises(HTTPException) as error:
        await compilation.compilation_service.create("u", "p", draft_revision=3,
            main_file="main.tex", idempotency_key="key")
    assert error.value.status_code == 403
    read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("grant_fails", [False, True])
async def test_new_run_and_exact_compile_grant_share_admission_transaction(monkeypatch, grant_fails):
    from app.agent.runtime.run_manager import RunManager
    from app.services import redis_streams
    from app.workspaces.drafts import draft_service
    monkeypatch.setattr(compilation.settings, "sandbox_enabled", True)
    monkeypatch.setattr(compilation.settings, "accept_new_runs", True)
    monkeypatch.setattr(draft_service, "get_revision", AsyncMock(return_value={"files": {"chosen.tex": "text"}}))
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[SimpleNamespace(id="p"), None, None]), execute=AsyncMock())
    inside = False
    @asynccontextmanager
    async def scope():
        nonlocal inside
        inside = True
        try:
            yield session
        finally:
            inside = False
    monkeypatch.setattr(compilation, "session_scope", scope)
    monkeypatch.setattr(compilation.conversation_repository, "create_thread", AsyncMock(return_value=SimpleNamespace(id="t")))
    monkeypatch.setattr(compilation.conversation_repository, "create_run", AsyncMock(return_value=SimpleNamespace(id="r")))
    async def grant(*args, **kwargs):
        assert inside and kwargs["session"] is session
        assert args == ("u", "p", "r", "compile")
        assert kwargs["target_path"] == "chosen.tex"
        assert "shared_write_authorized" not in kwargs
        if grant_fails:
            raise HTTPException(409, "Pinned draft unavailable")
    grant_call = AsyncMock(side_effect=grant)
    async def approve(*args, **kwargs):
        assert inside and kwargs["session"] is session
        assert args == ("u", "r", True)
    approval = AsyncMock(side_effect=approve)
    monkeypatch.setattr(compilation.workspace_service, "create_task_authorization", grant_call)
    monkeypatch.setattr(compilation.workspace_service, "approve_task", approval)
    monkeypatch.setattr(RunManager, "_run_dict", staticmethod(lambda run: {"id": run.id}))
    async def publish(*_args, **_kwargs):
        assert not inside
    publication = AsyncMock(side_effect=publish)
    monkeypatch.setattr(redis_streams, "publish", publication)
    request = dict(draft_revision=3, main_file="chosen.tex", idempotency_key="key", confirmed=True)
    if grant_fails:
        with pytest.raises(HTTPException):
            await compilation.compilation_service.create("u", "p", **request)
        publication.assert_not_awaited()
        approval.assert_not_awaited()
    else:
        assert await compilation.compilation_service.create("u", "p", **request) == {"id": "r"}
        grant_call.assert_awaited_once()
        approval.assert_awaited_once()
        publication.assert_awaited_once()


@pytest.mark.asyncio
async def test_compile_authorization_pins_requested_main_and_never_grants_shared_write(monkeypatch, tmp_path):
    from app.models.orm import Run
    from app.models.workspace import WorkspaceTaskAuthorization
    from app.workspaces import service
    from app.workspaces.instructions import project_instructions
    workspace = service.WorkspaceService()
    project = SimpleNamespace(id="p", user_id="u")
    run = SimpleNamespace(user_id="u", input_json={"project_id": "p", "draft_revision": 3, "draft_base_version_id": "v"})
    draft = SimpleNamespace(revision=3, id="d3", base_version_id="v", main_file="main.tex",
        files={"main.tex": "main", "chosen.tex": "chosen"}, assets={})
    rows = {}
    async def get(model, key):
        return run if model is Run else rows.get(key)
    def add(row):
        assert isinstance(row, WorkspaceTaskAuthorization)
        row.status = "pending"
        rows[row.run_id] = row
    session = SimpleNamespace(get=AsyncMock(side_effect=get), scalar=AsyncMock(return_value=draft),
        scalars=AsyncMock(return_value=[]), add=Mock(side_effect=add), flush=AsyncMock(), execute=AsyncMock())
    monkeypatch.setattr(workspace, "project", AsyncMock(return_value=project))
    monkeypatch.setattr(workspace, "sources_valid", AsyncMock())
    monkeypatch.setattr(workspace, "log", AsyncMock())
    monkeypatch.setattr(service.settings, "sandbox_user_enabled", True)
    monkeypatch.setattr(service.settings, "workspace_storage_dir", str(tmp_path))
    monkeypatch.setattr(project_instructions, "preview", Mock(return_value={"published": None}))
    authorization = await workspace.create_task_authorization("u", "p", "r", "compile",
        target_path="chosen.tex", session=session)
    scope = authorization["scope"]
    assert scope["task_type"] == "compile"
    assert scope["target_path"] == scope["main_file"] == "chosen.tex"
    assert scope["draft_revision"] == 3 and scope["draft_revision_id"] == "d3"
    assert scope["draft_files"] == draft.files
    assert scope["attachment_ids"] == scope["source_ids"] == scope["skill_versions"] == []
    assert scope["shared_write_authorized"] is False
    assert authorization["status"] == "pending"
    await workspace.approve_task("u", "r", True, session=session)
    assert rows["r"].status == "approved"
