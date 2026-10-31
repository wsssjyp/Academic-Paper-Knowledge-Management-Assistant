"""Compile entry names come from pinned drafts and immutable task approval."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langgraph.store.memory import InMemoryStore

from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.agent.tools.workspace_request import WorkspaceTaskArgs, request_workspace_task


@pytest.fixture
def preflight(monkeypatch):
    from app import db
    from app.config import settings
    from app.repositories.conversation import conversation_repository
    from app.workspaces import draft_memory
    from app.agent.middleware.workspace import WorkspaceTaskMiddleware

    monkeypatch.setattr(settings, "sandbox_enabled", True)
    row = SimpleNamespace(user_id="u", status="running", input_json={"project_id": "p", "draft_revision": 5}, state_json={})
    draft = {"revision": 5, "main_file": "template.tex", "files": {"template.tex": "body", "appendix.tex": "extra"}}

    @asynccontextmanager
    async def session():
        yield object()

    get_draft = AsyncMock(return_value=draft)
    update = AsyncMock()
    async def authorize(self, state):
        return {"control": {**state["control"], "task_authorized": True}}
    middleware = AsyncMock(side_effect=authorize)
    monkeypatch.setattr(db, "session_scope", session)
    monkeypatch.setattr(conversation_repository, "get_run_for_update", AsyncMock(return_value=row))
    monkeypatch.setattr(conversation_repository, "update_run", update)
    monkeypatch.setattr(draft_memory, "load_draft", get_draft)
    # Preserve the descriptor's self parameter for the fake middleware.
    async def before(self, state):
        return await middleware(self, state)
    monkeypatch.setattr(WorkspaceTaskMiddleware, "before_agent", before)
    return SimpleNamespace(draft=draft, get_draft=get_draft, update=update, middleware=middleware,
        context=ToolContext(run_id="r", user_id="u", project_id="p", thread_id="t"))


@pytest.mark.asyncio
@pytest.mark.parametrize("target,expected", [(None, "template.tex"), ("appendix.tex", "appendix.tex")])
async def test_compile_scope_uses_pinned_main_or_explicit_existing_target(preflight, target, expected):
    result = await request_workspace_task(WorkspaceTaskArgs(task_type="compile", target_path=target), preflight.context)
    assert result["status"] == "authorized"
    assert result["runtime_updates"]["control"]["target_path"] == expected
    assert preflight.update.await_args.kwargs["state"]["workspace_task_scope"]["target_path"] == expected
    assert preflight.get_draft.await_args.args[-1] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["main.tex", "missing.tex", "references.bib"])
async def test_invalid_target_cannot_create_scope_or_approval(preflight, target):
    result = await request_workspace_task(WorkspaceTaskArgs(task_type="compile", target_path=target), preflight.context)
    assert result["status"] == "invalid_target"
    assert result["main_file"] == "template.tex"
    assert "template.tex" in result["tex_files"]
    assert "runtime_updates" not in result
    preflight.update.assert_not_awaited()
    preflight.middleware.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_main_does_not_guess_a_tex_filename(preflight):
    preflight.draft["main_file"] = None
    result = await request_workspace_task(WorkspaceTaskArgs(task_type="compile"), preflight.context)
    assert result["status"] == "invalid_target"
    preflight.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_workspace_compile_defaults_to_approved_entry(monkeypatch):
    from app import db
    from app.agent.resources import agent_resources
    from app.agent.tools import workspace
    from app.workspaces import compilation

    auth = {"base_version_id": "v", "scope": {"task_type": "compile", "target_path": "template.tex",
        "draft_revision": 5, "draft_files": {"template.tex": "body"}, "draft_assets": {}}}
    monkeypatch.setattr(workspace, "_authorized", AsyncMock(return_value=auth))
    monkeypatch.setattr(agent_resources, "store", InMemoryStore())
    @asynccontextmanager
    async def session():
        yield SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(missing_facts=[])))
    monkeypatch.setattr(db, "session_scope", session)
    compile_call = AsyncMock(return_value={"exit_code": 0})
    monkeypatch.setattr(compilation, "compile_snapshot", compile_call)
    context = ToolContext(user_id="u", project_id="p", run_id="r")
    await workspace._compile(workspace.CompileArgs(), context)
    assert compile_call.await_args.kwargs["main_file"] == "template.tex"
    assert compile_call.await_args.kwargs["draft_revision"] == 5
    with pytest.raises(PermissionError, match="authorized target"):
        await workspace._compile(workspace.CompileArgs(main_path="main.tex"), context)
    assert compile_call.await_count == 1
    assert (await agent_resources.store.aget(("u", "workspace", "p", "compile_attempts"), "r")).value["count"] == 1


@pytest.mark.asyncio
async def test_reauthorization_is_rejected_without_executing_or_aborting_graph(monkeypatch):
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools import workspace_request

    handler = AsyncMock(side_effect=AssertionError("Must not change approved scope"))
    monkeypatch.setattr(workspace_request, "request_workspace_task", handler)
    registry = ToolRegistry()
    workspace_request.register_workspace_request_tool(registry)
    runtime = AgentRuntime(model=object(), tools=registry)
    state = {"control": {"run_id": "r", "project_id": "p", "task_type": "compile",
        "task_authorized": True, "target_path": "template.tex"}, "thread_data": {"user_id": "u", "thread_id": "t"}}
    call = {"name": "request_workspace_task", "id": "change", "args": {"task_type": "compile", "target_path": "other.tex"}}
    assert call["name"] not in runtime._allowed_tools(state["control"])
    receipts, _, messages = await runtime._execute_tool_call(call, state, [], [], [], runtime._governance(state), decision=None)
    assert receipts[-1]["status"] == "rejected"
    assert receipts[-1]["output"]["authorized_target"] == "template.tex"
    assert messages[-1].tool_call_id == "change"
    handler.assert_not_awaited()
    with pytest.raises(PermissionError, match="allowed execution scope"):
        await runtime._execute_tool_call({**call, "name": "sandbox_execute"}, state, [], [], [], runtime._governance(state), decision=None)
