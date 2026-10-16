"""Opt-in PostgreSQL 16 draft acceptance in UUID-owned isolated schemas."""
import asyncio
import io
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import pytest
import pytest_asyncio
from fastapi import HTTPException, UploadFile
from sqlalchemy import select, text, func
from test_phase21_postgres import database, migrate
from test_phase20_postgres import event_loop_policy
from app.models.workspace import WorkspaceVersion, WorkspaceCandidate, WorkspaceDraftRevision
from app.workspaces.schemas import DraftSave, DraftAccept, DraftMerge, ImportConfirm, CandidateCreate

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not os.environ.get('PHASE21_POSTGRES_TEST_URL'), reason='Explicit isolated PostgreSQL 16 URL required')]


@pytest_asyncio.fixture
async def context(database, monkeypatch, tmp_path):
    from app.workspaces import service, drafts
    from app.config import settings
    from app.repositories.conversation import ConversationRepository
    monkeypatch.setattr(service, 'session_scope', database.scope)
    monkeypatch.setattr(drafts, 'session_scope', database.scope)
    monkeypatch.setattr(settings, 'workspace_storage_dir', str(tmp_path / 'projects'))
    # The global service is the API's actual dependency. No memory substitute.
    service.workspace_service.bind_store(None)
    owner = 'draft-owner-' + uuid4().hex
    async with database.scope() as session:
        await ConversationRepository().ensure_user(session, owner)
    project = await service.workspace_service.create_project(owner, 'Draft acceptance')
    draft = await drafts.draft_service.get(owner, project['id'])
    return SimpleNamespace(db=database, owner=owner, project=project, draft=draft,
        workspace=service.workspace_service, drafts=drafts.draft_service)


@pytest.mark.asyncio
async def test_fresh_migration_and_upgrade_existing_0011(database):
    # Fresh migration has already run through the actual Alembic env.py fixture.
    async with database.engine.begin() as connection:
        for table in ('workspace_drafts', 'workspace_draft_revisions', 'workspace_imports'):
            assert await connection.scalar(text('SELECT to_regclass(:name)'), {'name': f'{database.schema}.{table}'})
        # Reconstruct only the new empty schema portion to exercise upgrade from
        # a real pre-0012 shape. These are UUID-owned test schemas, never app data.
        for table in ('workspace_imports', 'workspace_draft_revisions', 'workspace_drafts'):
            await connection.execute(text(f'DROP TABLE "{database.schema}"."{table}"'))
        await connection.execute(text(f'ALTER TABLE "{database.schema}".workspace_versions DROP COLUMN assets, DROP COLUMN main_file'))
        await connection.execute(text(f"UPDATE \"{database.schema}\".alembic_version SET version_num='0011_phase22_chat'"))
    await migrate(database)
    async with database.engine.begin() as connection:
        assert await connection.scalar(text('SELECT to_regclass(:name)'), {'name': f'{database.schema}.workspace_draft_revisions'})
        columns = await connection.execute(text('SELECT column_name FROM information_schema.columns WHERE table_schema=:schema AND table_name=\'workspace_versions\''), {'schema': database.schema})
        assert {'assets', 'main_file'} <= set(columns.scalars())


@pytest.mark.asyncio
async def test_real_concurrent_saves_optimistic_conflict_and_revision_history(context):
    ctx = context
    async def save(content):
        return await ctx.drafts.save(ctx.owner, ctx.project['id'], DraftSave(base_revision=0, files={'main.tex': content}, main_file='main.tex'))
    outcomes = await asyncio.gather(save('writer A'), save('writer B'), return_exceptions=True)
    assert len([r for r in outcomes if isinstance(r, dict)]) == 1
    conflicts = [r for r in outcomes if isinstance(r, HTTPException)]
    assert len(conflicts) == 1 and conflicts[0].status_code == 409
    old = await ctx.drafts.get_revision(ctx.owner, ctx.project['id'], 0)
    assert old['files'] == ctx.draft['files']
    assert (await ctx.drafts.get(ctx.owner, ctx.project['id']))['revision'] == 1
    async with ctx.db.scope() as session:
        assert await session.scalar(select(func.count()).select_from(WorkspaceDraftRevision)) == 2
    with pytest.raises(HTTPException) as failure:
        await ctx.drafts.get('other', ctx.project['id'])
    assert failure.value.status_code == 404


@pytest.mark.asyncio
async def test_accept_all_files_and_resource_atomically_and_rollback(context, monkeypatch):
    ctx = context
    project_id = ctx.project['id']
    preflight = await ctx.drafts.preflight(ctx.owner, project_id, [
        UploadFile(filename='main.tex', file=io.BytesIO(b'\\includegraphics{figure.png}')),
        UploadFile(filename='refs.bib', file=io.BytesIO(b'@book{test}')),
        UploadFile(filename='figure.png', file=io.BytesIO(b'PNG project resource'))])
    imported = await ctx.drafts.confirm_import(ctx.owner, project_id, preflight['import_id'], ImportConfirm(base_revision=0, overwrite=True, main_file='main.tex'))
    formal = ctx.project['current_version_id']
    candidate = await ctx.workspace.candidate(ctx.owner, project_id, CandidateCreate(base_version_id=formal, path='other.tex', content='candidate'))
    merged = await ctx.drafts.merge_candidate(ctx.owner, project_id, DraftMerge(base_revision=imported['revision'], candidate_id=candidate['id']))
    original_log = ctx.workspace.log
    async def fail_after_version(session, project, kind, **details):
        if kind == 'candidate_accepted':
            raise RuntimeError('injected provenance failure')
        return await original_log(session, project, kind, **details)
    monkeypatch.setattr(ctx.workspace, 'log', fail_after_version)
    payload = DraftAccept(base_revision=merged['revision'], base_version_id=formal)
    with pytest.raises(RuntimeError, match='provenance failure'):
        await ctx.drafts.accept(ctx.owner, project_id, payload)
    async with ctx.db.scope() as session:
        assert await session.scalar(select(func.count()).select_from(WorkspaceVersion)) == 1
        assert (await session.get(WorkspaceCandidate, candidate['id'])).status == 'pending'
    assert (await ctx.workspace.get_project(ctx.owner, project_id))['current_version_id'] == formal
    monkeypatch.setattr(ctx.workspace, 'log', original_log)
    accepted = await ctx.drafts.accept(ctx.owner, project_id, payload)
    async with ctx.db.scope() as session:
        version = await session.get(WorkspaceVersion, accepted['version_id'])
        assert version.files['main.tex'] == '\\includegraphics{figure.png}'
        assert version.files['refs.bib'] == '@book{test}' and version.files['other.tex'] == 'candidate'
        assert version.assets == imported['assets']
        assert (await session.get(WorkspaceCandidate, candidate['id'])).status == 'accepted'
    from app.workspaces.service import project_dir
    folder = project_dir(ctx.owner, project_id) / 'versions' / accepted['version_id']
    assert (folder / 'figure.png').read_bytes() == b'PNG project resource'
    with pytest.raises(HTTPException) as failure:
        await ctx.drafts.accept(ctx.owner, project_id, payload)
    assert failure.value.status_code == 409


@pytest.mark.asyncio
async def test_authorized_frozen_draft_range_and_three_way_merge(context):
    from app.repositories.conversation import ConversationRepository
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent
    ctx = context
    project_id = ctx.project['id']
    saved = await ctx.drafts.save(ctx.owner, project_id, DraftSave(base_revision=0, files={'main.tex': 'a\nb\nc\n'}, main_file='main.tex'))
    async with ctx.db.scope() as session:
        thread = await ConversationRepository().create_thread(session, user_id=ctx.owner, project_id=project_id)
        run = await ConversationRepository().create_run(session, thread_id=thread.id, user_id=ctx.owner, goal='write', input_scope={'project_id': project_id})
        run_id = run.id
        await transition_run(session, run_id, RunEvent.CLAIM, user_id=ctx.owner)
    auth = await ctx.workspace.create_task_authorization(ctx.owner, project_id, run_id, 'writing', target_path='main.tex', target_range={'start_line': 3, 'end_line': 3})
    assert auth['scope']['draft_revision'] == saved['revision']
    assert auth['scope']['draft_files']['main.tex'] == 'a\nb\nc\n'
    await ctx.workspace.approve_task(ctx.owner, run_id, True)
    await ctx.drafts.save(ctx.owner, project_id, DraftSave(base_revision=1, files={'main.tex': 'A\nb\nc\n'}, main_file='main.tex'))
    from app.workspaces.tools import read_file
    frozen = await read_file(user_id=ctx.owner, project_id=project_id, run_id=run_id, path='main.tex')
    assert frozen['content'] == 'a\nb\nc\n' and frozen['draft_revision'] == 1
    candidate = await ctx.workspace.candidate(ctx.owner, project_id, CandidateCreate(base_version_id=ctx.project['current_version_id'], path='main.tex', content='a\nb\nC\n'), run_id=run_id)
    merged = await ctx.drafts.merge_candidate(ctx.owner, project_id, DraftMerge(base_revision=2, candidate_id=candidate['id']))
    assert merged['files']['main.tex'] == 'A\nb\nC\n'
    assert not merged['conflicts']
    with pytest.raises(HTTPException) as failure:
        await ctx.workspace.candidate(ctx.owner, project_id, CandidateCreate(base_version_id=ctx.project['current_version_id'], path='main.tex', content='Z\nb\nC\n'), run_id=run_id)
    assert failure.value.status_code == 403
    # The immutable authorization still points to the original saved draft.
    assert (await ctx.workspace.get_task_authorization(ctx.owner, run_id))['scope']['draft_files']['main.tex'] == 'a\nb\nc\n'
