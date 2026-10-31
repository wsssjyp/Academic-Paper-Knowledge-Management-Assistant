"""Real transactions for formal rebases and queued immutable skill identities."""
import os
import pytest
from sqlalchemy import select
from test_phase23_postgres import context, database
from test_phase20_postgres import event_loop_policy
from app.workspaces.schemas import DraftSave, DraftAccept, FileEdit
from app.models.workspace_skills import ProjectSkillBinding, WorkspaceSkill
from app.repositories.conversation import ConversationRepository

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not os.environ.get('PHASE21_POSTGRES_TEST_URL'), reason='Explicit isolated PostgreSQL 16 URL required')]


@pytest.mark.asyncio
async def test_formal_rebase_preserves_both_sides_and_accepts_atomically(context):
    ctx = context
    initial = ctx.draft['files']
    path = ctx.draft['main_file']
    await ctx.drafts.save(ctx.owner, ctx.project['id'], DraftSave(base_revision=0,
        files={**initial, path: '% local\n' + initial[path]}, main_file=path))
    formal = await ctx.workspace.edit(ctx.owner, ctx.project['id'], FileEdit(path=path,
        content=initial[path] + '\n% formal\n', base_version_id=ctx.draft['base_version_id']))
    rebased = await ctx.drafts.rebase(ctx.owner, ctx.project['id'], 1)
    assert rebased['base_version_id'] == formal['id']
    assert not rebased['conflicts']
    assert rebased['files'][path].startswith('% local\n')
    assert rebased['files'][path].endswith('% formal\n')
    accepted = await ctx.drafts.accept(ctx.owner, ctx.project['id'], DraftAccept(
        base_revision=rebased['revision'], base_version_id=formal['id']))
    assert accepted['draft']['files'] == rebased['files']


@pytest.mark.asyncio
async def test_queue_skill_pins_survive_project_activation_change(context):
    ctx = context
    repository = ConversationRepository()
    async with ctx.db.scope() as session:
        for identifier in ('release-a', 'release-b'):
            session.add(WorkspaceSkill(id=identifier, user_id=ctx.owner, name='custom', version=identifier,
                status='active', manifest={'sha256': identifier, 'files': []}))
        await session.flush()
        session.add(ProjectSkillBinding(id='binding', project_id=ctx.project['id'], user_id=ctx.owner,
            name='custom', skill_id='release-a', history=[]))
        thread = await repository.create_thread(session, user_id=ctx.owner, project_id=ctx.project['id'])
        thread_id = thread.id
    async with ctx.db.scope() as session:
        run = await repository.create_run(session, thread_id=thread_id, user_id=ctx.owner, goal='write',
            idempotency_key='skill-request', input_scope={'task_type': 'writing', 'target_path': 'main.tex'})
        run_id = run.id
        assert run.input_json['workspace_skill_versions'][0]['skill_id'] == 'release-a'
    async with ctx.db.scope() as session:
        binding = await session.scalar(select(ProjectSkillBinding).where(ProjectSkillBinding.id == 'binding'))
        binding.skill_id = 'release-b'
    async with ctx.db.scope() as session:
        repeated = await repository.create_run(session, thread_id=thread_id, user_id=ctx.owner, goal='write',
            idempotency_key='skill-request', input_scope={'task_type': 'writing', 'target_path': 'main.tex'})
        assert repeated.id == run_id
        assert repeated.input_json['workspace_skill_versions'][0]['skill_id'] == 'release-a'
    authorization = await ctx.workspace.create_task_authorization(ctx.owner, ctx.project['id'], run_id,
        'writing', target_path='main.tex', skill_versions=[{'skill_id': 'release-b'}])
    assert authorization['scope']['skill_versions'][0]['skill_id'] == 'release-a'
