"""Opt-in real PostgreSQL 16 workspace/version acceptance in owned schemas.

Uses PHASE20_POSTGRES_TEST_URL and the phase-20 fixture's loopback test-database
guard. Each test migrates fresh random schemas and stores files only in tmp_path.
No model, MCP, sandbox, or production workspace is exercised by these checks.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from test_phase20_postgres import event_loop_policy, isolated_db, postgres  # noqa: F401: pytest fixtures


pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE20_POSTGRES_TEST_URL"),
    reason="PHASE20_POSTGRES_TEST_URL unset: real PostgreSQL workspace acceptance NOT executed",
)]


class CandidatePayload(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


def proposal(base, *, path="chapters/experiment.tex", content="Proposed experiment"):
    return CandidatePayload(base_version_id=base, path=path, content=content,
        missing_facts=["experiment results"], source_ids=[])


@pytest_asyncio.fixture
async def workspace_context(postgres, monkeypatch, tmp_path):
    from app.config import settings
    from app.repositories.conversation import ConversationRepository
    import app.workspaces.service as workspace
    monkeypatch.setattr(workspace, "session_scope", postgres.session_scope)
    monkeypatch.setattr(settings, "workspace_storage_dir", str(tmp_path / "projects"))
    service = workspace.WorkspaceService()
    service.bind_store(postgres.store, backend="postgres")
    user, other_user = "phase19-user-" + uuid4().hex, "phase19-other-" + uuid4().hex
    repo = ConversationRepository()
    async with postgres.session_scope() as session:
        await repo.ensure_user(session, user)
        await repo.ensure_user(session, other_user)
    project = await service.create_project(user, "  Workspace acceptance  ")
    return SimpleNamespace(db=postgres, service=service, user=user,
        other_user=other_user, project=project, storage=tmp_path / "projects")


@pytest.mark.asyncio
async def test_project_edit_creates_immutable_version_and_updates_real_store(workspace_context):
    ctx = workspace_context
    from app.models.workspace import WorkspaceVersion
    from app.workspaces.service import project_dir
    project_id, initial = ctx.project["id"], ctx.project["current_version_id"]
    before = await ctx.service.files(ctx.user, project_id, initial)
    assert before and ctx.project["name"] == "Workspace acceptance"
    edited = await ctx.service.edit(ctx.user, project_id, SimpleNamespace(
        base_version_id=initial, path="chapters/experiment.tex", content="An immutable draft"))
    assert edited["id"] != initial and edited["parent_id"] == initial
    assert await ctx.service.files(ctx.user, project_id, initial) == before
    current = await ctx.service.get_project(ctx.user, project_id)
    assert current["current_version_id"] == edited["id"]
    stored = await ctx.db.store.aget(("workspaces", ctx.user), project_id)
    assert stored.value["version_id"] == edited["id"]
    folder = project_dir(ctx.user, project_id) / "versions" / edited["id"]
    assert (folder / "chapters/experiment.tex").read_text(encoding="utf-8") == "An immutable draft"
    async with ctx.db.session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(WorkspaceVersion)
            .where(WorkspaceVersion.project_id == project_id)) == 2


@pytest.mark.asyncio
async def test_candidate_reject_then_accept_and_duplicate_decision(workspace_context):
    ctx = workspace_context
    from app.models.workspace import WorkspaceCandidate, WorkspaceVersion
    project_id, initial = ctx.project["id"], ctx.project["current_version_id"]
    rejected = await ctx.service.candidate(ctx.user, project_id, proposal(initial, content="Discarded draft"))
    outcome = await ctx.service.decide_candidate(ctx.user, project_id, rejected["id"], False)
    assert outcome["status"] == "rejected"
    assert (await ctx.service.get_project(ctx.user, project_id))["current_version_id"] == initial
    accepted = await ctx.service.candidate(ctx.user, project_id, proposal(initial, content="Accepted draft"))
    version = await ctx.service.decide_candidate(ctx.user, project_id, accepted["id"], True)
    assert version["files"]["chapters/experiment.tex"] == "Accepted draft"
    assert "experiment results" in version["missing_facts"]
    with pytest.raises(HTTPException) as failure:
        await ctx.service.decide_candidate(ctx.user, project_id, accepted["id"], True)
    assert failure.value.status_code == 409
    async with ctx.db.session_scope() as session:
        assert (await session.get(WorkspaceCandidate, accepted["id"])).status == "accepted"
        assert (await session.get(WorkspaceCandidate, rejected["id"])).status == "rejected"
        assert await session.scalar(select(func.count()).select_from(WorkspaceVersion)
            .where(WorkspaceVersion.project_id == project_id)) == 2


@pytest.mark.asyncio
async def test_concurrent_old_base_edits_and_stale_candidate_reject(workspace_context):
    ctx = workspace_context
    from app.models.workspace import WorkspaceCandidate, WorkspaceVersion
    project_id, initial = ctx.project["id"], ctx.project["current_version_id"]
    candidate = await ctx.service.candidate(ctx.user, project_id, proposal(initial))
    async def edit(content):
        return await ctx.service.edit(ctx.user, project_id, SimpleNamespace(
            base_version_id=initial, path="chapters/experiment.tex", content=content))
    outcomes = await asyncio.gather(edit("Writer A"), edit("Writer B"), return_exceptions=True)
    successes = [value for value in outcomes if isinstance(value, dict)]
    conflicts = [value for value in outcomes if isinstance(value, HTTPException)]
    assert len(successes) == len(conflicts) == 1
    assert conflicts[0].status_code == 409
    with pytest.raises(HTTPException) as failure:
        await ctx.service.decide_candidate(ctx.user, project_id, candidate["id"], True)
    assert failure.value.status_code == 409
    assert (await ctx.service.get_project(ctx.user, project_id))["current_version_id"] == successes[0]["id"]
    async with ctx.db.session_scope() as session:
        assert (await session.get(WorkspaceCandidate, candidate["id"])).status == "pending"
        assert await session.scalar(select(func.count()).select_from(WorkspaceVersion)
            .where(WorkspaceVersion.project_id == project_id)) == 2


@pytest.mark.asyncio
async def test_restore_creates_new_version_without_rewriting_history(workspace_context):
    ctx = workspace_context
    project_id, initial = ctx.project["id"], ctx.project["current_version_id"]
    original = {item["path"]: item["content"] for item in await ctx.service.files(ctx.user, project_id, initial)}
    edit = await ctx.service.edit(ctx.user, project_id, SimpleNamespace(
        base_version_id=initial, path="chapters/experiment.tex", content="Changed content"))
    restored = await ctx.service.restore(ctx.user, project_id, initial, edit["id"])
    assert restored["id"] not in {initial, edit["id"]}
    assert restored["parent_id"] == edit["id"] and restored["reason"] == "restore"
    assert restored["files"] == original
    previous = await ctx.service.files(ctx.user, project_id, edit["id"])
    assert any(item["path"] == "chapters/experiment.tex" and item["content"] == "Changed content" for item in previous)
    with pytest.raises(HTTPException) as failure:
        await ctx.service.restore(ctx.user, project_id, initial, edit["id"])
    assert failure.value.status_code == 409


@pytest.mark.asyncio
async def test_cross_user_and_path_permissions_preserve_workspace(workspace_context):
    ctx = workspace_context
    from app.models.workspace import WorkspaceVersion
    project_id, initial = ctx.project["id"], ctx.project["current_version_id"]
    forbidden = [
        lambda: ctx.service.get_project(ctx.other_user, project_id),
        lambda: ctx.service.files(ctx.other_user, project_id, initial),
        lambda: ctx.service.edit(ctx.other_user, project_id, SimpleNamespace(
            base_version_id=initial, path="chapters/experiment.tex", content="Unauthorized")),
        lambda: ctx.service.candidate(ctx.other_user, project_id, proposal(initial)),
        lambda: ctx.service.restore(ctx.other_user, project_id, initial, initial),
    ]
    for action in forbidden:
        with pytest.raises(HTTPException) as failure:
            await action()
        assert failure.value.status_code == 404
    for path in ["../outside.tex", "/absolute.tex", "C:/absolute.tex", "chapters\\escape.tex", "payload.exe"]:
        with pytest.raises(HTTPException) as failure:
            await ctx.service.edit(ctx.user, project_id, SimpleNamespace(
                base_version_id=initial, path=path, content="Unauthorized"))
        assert failure.value.status_code == 422
    assert (await ctx.service.get_project(ctx.user, project_id))["current_version_id"] == initial
    assert await ctx.service.list_projects(ctx.other_user) == []
    async with ctx.db.session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(WorkspaceVersion)
            .where(WorkspaceVersion.project_id == project_id)) == 1
    assert not (ctx.storage.parent / "outside.tex").exists()
