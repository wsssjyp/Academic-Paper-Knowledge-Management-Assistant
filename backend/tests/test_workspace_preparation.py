"""Preparation failures do not freeze an approval that was never created."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from langgraph.errors import GraphInterrupt

from app.agent.tools.capabilities import ToolContext
from app.agent.tools.workspace_request import request_workspace_task, WorkspaceTaskArgs


@pytest.fixture
def context(monkeypatch):
    from app import db
    from app.config import settings
    from app.repositories.conversation import conversation_repository
    from app.agent.middleware.workspace import WorkspaceTaskMiddleware
    monkeypatch.setattr(settings, 'sandbox_enabled', True)
    monkeypatch.setattr(settings, 'sandbox_user_enabled', False)
    row = SimpleNamespace(user_id='u', status='running', input_json={'project_id': 'p', 'draft_revision': 3}, state_json={})
    session = SimpleNamespace(get=AsyncMock(return_value=None))
    @asynccontextmanager
    async def scope():
        yield session
    async def update(db, run_id, *, state):
        row.state_json = state
    monkeypatch.setattr(db, 'session_scope', scope)
    monkeypatch.setattr(conversation_repository, 'get_run_for_update', AsyncMock(return_value=row))
    monkeypatch.setattr(conversation_repository, 'update_run', update)
    prepare = AsyncMock(return_value={'control': {'task_authorized': True}})
    monkeypatch.setattr(WorkspaceTaskMiddleware, 'before_agent', prepare)
    monkeypatch.setattr('app.workspaces.draft_memory.load_draft', AsyncMock(return_value={'files': {'template.tex': 'Pinned'}}))
    return SimpleNamespace(row=row, session=session, prepare=prepare,
        tool=ToolContext(run_id='r', user_id='u', project_id='p', thread_id='t'))


@pytest.mark.asyncio
async def test_failed_preflight_clears_orphan_scope_and_finishes_request(context):
    context.prepare.side_effect = HTTPException(409, 'Material integrity failure')
    result = await request_workspace_task(WorkspaceTaskArgs(task_type='compile', target_path='template.tex'), context.tool)
    assert result['status'] == 'preparation_failed'
    assert '409' in result['runtime_updates']['final_answer']['summary']
    assert 'workspace_task_scope' not in context.row.state_json
    assert context.row.state_json['workspace_scope_history'][0]['reason'] == 'preparation_failed'


@pytest.mark.asyncio
async def test_orphan_marker_without_authorization_can_be_replaced(context):
    context.row.state_json = {'workspace_task_scope': {'target_path': 'old.tex'}}
    result = await request_workspace_task(WorkspaceTaskArgs(task_type='compile', target_path='template.tex'), context.tool)
    assert result['status'] == 'authorized'
    assert context.row.state_json['workspace_task_scope']['target_path'] == 'template.tex'
    assert context.row.state_json['workspace_scope_history'][0]['scope']['target_path'] == 'old.tex'


@pytest.mark.asyncio
async def test_real_authorization_binding_remains_immutable(context):
    context.row.state_json = {'workspace_task_scope': {'target_path': 'old.tex'}}
    context.session.get.return_value = SimpleNamespace(status='pending')
    with pytest.raises(ValueError, match='immutable'):
        await request_workspace_task(WorkspaceTaskArgs(task_type='compile', target_path='template.tex'), context.tool)
    assert context.row.state_json['workspace_task_scope']['target_path'] == 'old.tex'
    context.prepare.assert_not_awaited()


@pytest.mark.asyncio
async def test_approval_interrupt_does_not_clear_scope(context):
    context.prepare.side_effect = GraphInterrupt()
    with pytest.raises(GraphInterrupt):
        await request_workspace_task(WorkspaceTaskArgs(task_type='compile', target_path='template.tex'), context.tool)
    assert context.row.state_json['workspace_task_scope']['target_path'] == 'template.tex'
    assert 'workspace_scope_history' not in context.row.state_json


@pytest.mark.asyncio
async def test_missing_main_tex_is_rejected_before_authorization(context):
    result = await request_workspace_task(WorkspaceTaskArgs(task_type='compile', target_path='main.tex'), context.tool)
    assert result['status'] == 'preparation_failed'
    assert '422' in result['runtime_updates']['final_answer']['summary']
    context.prepare.assert_not_awaited()
    assert 'workspace_task_scope' not in context.row.state_json


@pytest.mark.asyncio
async def test_skill_metadata_does_not_prepare_all_project_materials(monkeypatch):
    from app.agent.skills import workspace
    from app.workspaces.service import workspace_service
    validate = AsyncMock()
    snapshot = AsyncMock(side_effect=AssertionError('Do not scan unrelated materials'))
    monkeypatch.setattr(workspace_service, 'validate_run', validate)
    monkeypatch.setattr(workspace_service, 'snapshot', snapshot)
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: []))))
    monkeypatch.setattr(workspace, 'session_scope', scope)
    assert await workspace.workspace_skill_service.bindings('u', 'p') == []
    validate.assert_awaited_once_with('u', 'p')
    snapshot.assert_not_awaited()
