"""Draft boundaries without external services; PostgreSQL acceptance stays separate."""
import hashlib
import asyncio
import io
import stat
import zipfile
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException, UploadFile
from app.workspaces import drafts
from app.workspaces.schemas import DraftSave, DraftAction, DraftAccept, DraftMerge, ImportConfirm
from app.models.workspace import WorkspaceDraft, WorkspaceDraftRevision, WorkspaceVersion, WorkspaceCandidate


class MemorySession:
    def __init__(self):
        self.rows = []
    def add(self, row):
        self.rows.append(row)
    async def flush(self):
        pass
    async def get(self, model, key):
        return next((r for r in self.rows if isinstance(r, model) and getattr(r, 'id', getattr(r, 'project_id', None)) == key), None)
    async def scalar(self, query):
        rows = await self.scalars(query)
        return next(iter(rows), None)
    async def scalars(self, query):
        model = query.column_descriptions[0]['entity']
        parameters = query.compile().params
        rows = [r for r in self.rows if isinstance(r, model)]
        for key, value in parameters.items():
            field = key.rsplit('_', 1)[0]
            rows = [r for r in rows if (getattr(r, field) in value if isinstance(value, list) else getattr(r, field) == value)]
        return rows


@pytest.fixture
def context(monkeypatch, tmp_path):
    session = MemorySession()
    project = SimpleNamespace(id='project', user_id='owner', current_version_id='formal')
    version = WorkspaceVersion(id='formal', project_id='project', files={'main.tex': 'a\nb\nc\n'}, assets={}, main_file='main.tex', missing_facts=[], source_ids=[])
    session.add(version)
    @asynccontextmanager
    async def scope():
        yield session
    async def owned(db, user, project_id, **kwargs):
        if user != 'owner' or project_id != project.id:
            raise HTTPException(404, 'Missing')
        return project
    monkeypatch.setattr(drafts, 'session_scope', scope)
    monkeypatch.setattr(drafts.workspace_service, 'project', owned)
    monkeypatch.setattr(drafts.workspace_service, 'log', AsyncMock())
    monkeypatch.setattr(drafts.workspace_service, 'sync_store', AsyncMock())
    monkeypatch.setattr(drafts.workspace_service, 'new_version', AsyncMock(return_value=SimpleNamespace(id='accepted')))
    from app.config import settings
    monkeypatch.setattr(settings, 'workspace_storage_dir', str(tmp_path / 'projects'))
    return SimpleNamespace(session=session, project=project, service=drafts.DraftService())


@pytest.mark.asyncio
async def test_immutable_save_stale_conflict_and_refresh(context):
    ctx = context
    before = await ctx.service.get('owner', 'project')
    saved = await ctx.service.save('owner', 'project', DraftSave(base_revision=0, files={'main.tex': 'edited'}, main_file='main.tex'))
    assert saved['revision'] == 1
    drafts.workspace_service.log.assert_awaited_with(ctx.session, ctx.project, 'draft_updated',
        revision=1, base_version_id='formal', main_file='main.tex')
    assert (await ctx.service.get_revision('owner', 'project', 0))['files'] == before['files']
    assert (await ctx.service.get('owner', 'project'))['files']['main.tex'] == 'edited'
    with pytest.raises(HTTPException) as exc:
        await ctx.service.save('owner', 'project', DraftSave(base_revision=0, files={}, main_file=None))
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        await ctx.service.get_revision('other', 'project', 0)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_draft_initialization_and_reads_do_not_wait_for_execution_lock(context, monkeypatch):
    owned = drafts.workspace_service.project
    waiting = asyncio.Event()
    async def busy_project(session, user, project_id, **kwargs):
        if kwargs.get('lock'):
            await waiting.wait()  # Simulate a slow sandbox holding the user lock.
        return await owned(session, user, project_id, **kwargs)
    monkeypatch.setattr(drafts.workspace_service, 'project', busy_project)
    async with asyncio.timeout(1):
        first = await context.service.get('owner', 'project')
        again = await context.service.get('owner', 'project')
    assert first['revision_id'] == again['revision_id']
    with pytest.raises(HTTPException) as denied:
        await context.service.get('other', 'project')
    assert denied.value.status_code == 404


@pytest.mark.asyncio
async def test_candidate_merge_preserves_disjoint_edits_and_blocks_overlap(context):
    ctx = context
    await ctx.service.get('owner', 'project')
    await ctx.service.save('owner', 'project', DraftSave(base_revision=0, files={'main.tex': 'A\nb\nc\n'}, main_file='main.tex'))
    for identifier, content in [('good', 'a\nb\nC\n'), ('conflict', 'Z\nb\nc\n')]:
        ctx.session.add(WorkspaceCandidate(id=identifier, project_id='project', base_version_id='formal', path='main.tex', content=content, status='pending', missing_facts=[], source_ids=[]))
    merged = await ctx.service.merge_candidate('owner', 'project', DraftMerge(base_revision=1, candidate_id='good'))
    assert merged['files']['main.tex'] == 'A\nb\nC\n'
    conflicted = await ctx.service.merge_candidate('owner', 'project', DraftMerge(base_revision=2, candidate_id='conflict'))
    assert conflicted['files'] == merged['files']
    assert conflicted['conflicts'][0]['incoming'] == 'Z\nb\nc\n'
    with pytest.raises(HTTPException) as exc:
        await ctx.service.accept('owner', 'project', DraftAccept(base_revision=3, base_version_id='formal'))
    assert exc.value.status_code == 409
    ctx.service._check(SimpleNamespace(revision=3), 3)


@pytest.mark.asyncio
async def test_accept_checks_formal_base_and_creates_one_version(context):
    ctx = context
    await ctx.service.get('owner', 'project')
    await ctx.service.save('owner', 'project', DraftSave(base_revision=0, files={'main.tex': 'one', 'other.tex': 'two'}, main_file='main.tex'))
    with pytest.raises(HTTPException):
        await ctx.service.accept('owner', 'project', DraftAccept(base_revision=1, base_version_id='stale'))
    result = await ctx.service.accept('owner', 'project', DraftAccept(base_revision=1, base_version_id='formal'))
    assert result['version_id'] == 'accepted'
    assert result['draft']['base_version_id'] == 'accepted'
    assert drafts.workspace_service.new_version.await_count == 1
    assert drafts.workspace_service.new_version.call_args.args[2] == {'main.tex': 'one', 'other.tex': 'two'}


def archive(entries, mode=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as handle:
        for name, data in entries:
            info = zipfile.ZipInfo(name)
            if mode:
                info.external_attr = mode << 16
            handle.writestr(info, data)
    return UploadFile(filename='project.zip', file=io.BytesIO(stream.getvalue()))


@pytest.mark.asyncio
async def test_import_preflight_confirm_resources_and_discard(context):
    ctx = context
    upload = archive([('main.tex', b'changed'), ('refs.bib', b'@book{}'), ('images/plot.png', b'PNG data')])
    inspected = await ctx.service.preflight('owner', 'project', [upload])
    assert next(f for f in inspected['files'] if f['path'] == 'main.tex')['overwrite']
    assert (await ctx.service.get('owner', 'project'))['revision'] == 0
    with pytest.raises(HTTPException) as exc:
        await ctx.service.confirm_import('owner', 'project', inspected['import_id'], ImportConfirm(base_revision=0))
    assert exc.value.status_code == 409
    saved = await ctx.service.confirm_import('owner', 'project', inspected['import_id'], ImportConfirm(base_revision=0, overwrite=True, main_file='main.tex'))
    entry = saved['assets']['images/plot.png']
    assert entry['sha256'] == hashlib.sha256(b'PNG data').hexdigest()
    assert await ctx.service.asset_bytes('owner', 'project', entry['sha256']) == b'PNG data'
    assert (await ctx.service.discard('owner', 'project', 1))['files']['main.tex'] == 'a\nb\nc\n'
    assert (await ctx.service.get_revision('owner', 'project', 1))['assets'] == saved['assets']


@pytest.mark.asyncio
@pytest.mark.parametrize('replace_defaults', [True, False])
async def test_uploaded_template_replaces_only_unchanged_defaults(context, replace_defaults):
    version = await context.session.get(WorkspaceVersion, 'formal')
    version.files = dict(drafts.TEMPLATE_FILES)
    version.files['chapters/introduction.tex'] = 'User research content'
    before = await context.service.get('owner', 'project')
    plan = await context.service.preflight('owner', 'project', [archive([
        ('template.tex', b'Uploaded template'), ('refs.bib', b'@book{}'),
        ('figure.png', b'image')])])
    assert 'main.tex' in plan['replaceable_defaults']
    assert 'chapters/introduction.tex' not in plan['replaceable_defaults']
    saved = await context.service.confirm_import('owner', 'project', plan['import_id'],
        ImportConfirm(base_revision=0, main_file='template.tex', replace_defaults=replace_defaults))
    assert ('main.tex' not in saved['files']) == replace_defaults
    assert saved['files']['chapters/introduction.tex'] == 'User research content'
    assert saved['files']['template.tex'] == 'Uploaded template'
    assert saved['main_file'] == 'template.tex'
    assert 'figure.png' in saved['assets']
    assert (await context.service.get_revision('owner', 'project', 0))['files'] == before['files']
    assert version.files == before['files']


@pytest.mark.asyncio
async def test_template_replacement_requires_imported_main(context):
    plan = await context.service.preflight('owner', 'project', [archive([('refs.bib', b'@book{}')])])
    assert plan['replaceable_defaults'] == []
    with pytest.raises(HTTPException) as exc:
        await context.service.confirm_import('owner', 'project', plan['import_id'],
            ImportConfirm(base_revision=0, main_file='main.tex', replace_defaults=True))
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_template_bundled_fonts_import_save_and_accept(context):
    source = (r'\setCJKmainfont{SimSun.ttc}[AutoFakeBold=true, Path=./SimSun/, Extension=.ttc]'
              '\n' + r'\newCJKfontfamily\kaishu{SimKai.ttf}[Path=./KaiTi/]')
    resources = {'SimSun/SIMSUN.TTC': b'ttcf-font', 'KaiTi/SIMKAI.TTF': b'\x00\x01\x00\x00-font',
                 'fonts/Latin.otf': b'OTTO-font'}
    plan = await context.service.preflight('owner', 'project', [archive([
        ('template.tex', source.encode()), ('bib_template.bib', b'@book{}'), *resources.items()])])
    assert plan['font_corrections'] == [
        {'path': 'template.tex', 'original': 'SimSun.ttc', 'replacement': 'SIMSUN.TTC'},
        {'path': 'template.tex', 'original': 'SimKai.ttf', 'replacement': 'SIMKAI.TTF'}]
    saved = await context.service.confirm_import('owner', 'project', plan['import_id'],
        ImportConfirm(base_revision=0, main_file='template.tex'))
    assert '{SIMSUN.TTC}' in saved['files']['template.tex']
    assert '{SIMKAI.TTF}' in saved['files']['template.tex']
    assert saved['main_file'] == 'template.tex'
    for path, data in resources.items():
        entry = saved['assets'][path]
        assert await context.service.asset_bytes('owner', 'project', entry['sha256']) == data
    updated = await context.service.save('owner', 'project', DraftSave(base_revision=1,
        files=saved['files'], assets=saved['assets'], main_file='template.tex'))
    await context.service.accept('owner', 'project', DraftAccept(
        base_revision=updated['revision'], base_version_id='formal'))
    assert drafts.workspace_service.new_version.call_args.kwargs['assets'] == saved['assets']


@pytest.mark.asyncio
@pytest.mark.parametrize('entries,mode', [([('../bad.tex', b'x')], None), ([('x.tex', b'x'), ('X.tex', b'y')], None), ([('x.tex', b'x')], stat.S_IFLNK | 0o777), ([('x.exe', b'x')], None), ([('a//b.tex', b'x')], None)])
async def test_import_rejects_unsafe_entries(context, entries, mode):
    with pytest.raises(HTTPException) as exc:
        await context.service.preflight('owner', 'project', [archive(entries, mode)])
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_import_capacity_and_explicit_multi_tex_main(context, monkeypatch):
    inspected = await context.service.preflight('owner', 'project', [archive([('one.tex', b'x'), ('two.tex', b'y')])])
    assert inspected['requires_main_file']
    with pytest.raises(HTTPException) as exc:
        await context.service.confirm_import('owner', 'project', inspected['import_id'], ImportConfirm(base_revision=0))
    assert exc.value.status_code == 422
    monkeypatch.setattr(drafts, 'MAX_TOTAL', 4)
    with pytest.raises(HTTPException) as exc:
        await context.service.preflight('owner', 'project', [archive([('one.tex', b'12345')])])
    assert exc.value.status_code == 413


@pytest.mark.parametrize('base,current,incoming,expected,conflict', [('a\nb\nc\n', 'A\nb\nc\n', 'a\nb\nC\n', 'A\nb\nC\n', False), ('a\n', 'A\n', 'B\n', 'A\n', True), ('a\n', 'new\na\n', 'other\na\n', 'new\na\n', True)])
def test_three_way_line_merges(base,current,incoming,expected,conflict):
    assert drafts.merge_text(base,current,incoming) == (expected,conflict)


def test_run_schema_retains_draft_revision_and_rejects_negative():
    from app.schemas import RunCreate
    from pydantic import ValidationError
    assert RunCreate(goal='write', draft_revision=0).model_dump()['draft_revision'] == 0
    assert RunCreate(goal='write').draft_revision is None
    with pytest.raises(ValidationError):
        RunCreate(goal='write', draft_revision=-1)


@pytest.mark.asyncio
async def test_run_api_forwards_explicit_revision_into_admission(monkeypatch):
    from app.api import runs
    from app.schemas import RunCreate
    monkeypatch.setattr(runs.settings, 'accept_new_runs', True)
    monkeypatch.setattr(runs.conversation_repository, 'get_thread', AsyncMock(return_value=SimpleNamespace(project_id='project')))
    admission = AsyncMock(return_value=SimpleNamespace(status='completed', input_json={'draft_revision': 7}))
    monkeypatch.setattr(runs.conversation_repository, 'create_run', admission)
    monkeypatch.setattr(runs, '_run_dict', lambda row: row.input_json)
    session = SimpleNamespace(commit=AsyncMock())
    result = await runs.create_run('thread', RunCreate(goal='write', project_id='project', draft_revision=7),
        idempotency_key=None, session=session, current_user=SimpleNamespace(id='owner'))
    assert admission.call_args.kwargs['input_scope']['draft_revision'] == 7
    assert result == {'draft_revision': 7}
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_discard_rejects_merged_candidates_and_save_preserves_provenance(context):
    ctx = context
    await ctx.service.get('owner', 'project')
    for identifier, path in [('merged', 'main.tex'), ('unmerged', 'other.tex')]:
        ctx.session.add(WorkspaceCandidate(id=identifier, project_id='project', base_version_id='formal', path=path,
            content='candidate text', status='pending', missing_facts=[], source_ids=[]))
    merged = await ctx.service.merge_candidate('owner', 'project', DraftMerge(base_revision=0, candidate_id='merged'))
    with pytest.raises(HTTPException) as failure:
        await ctx.service.save('owner', 'project', DraftSave(base_revision=1, files=merged['files'], main_file='main.tex', candidate_ids=[]))
    assert failure.value.status_code == 422
    assert (await ctx.service.get('owner', 'project'))['candidate_ids'] == ['merged']
    discarded = await ctx.service.discard('owner', 'project', 1)
    assert discarded['candidate_ids'] == []
    assert (await ctx.session.get(WorkspaceCandidate, 'merged')).status == 'rejected'
    assert (await ctx.session.get(WorkspaceCandidate, 'unmerged')).status == 'pending'
    with pytest.raises(HTTPException) as failure:
        await ctx.service.merge_candidate('owner', 'project', DraftMerge(base_revision=discarded['revision'], candidate_id='merged'))
    assert failure.value.status_code == 409
    assert any(call.args[2] == 'candidate_rejected' and call.kwargs['candidate_id'] == 'merged' for call in drafts.workspace_service.log.call_args_list)


@pytest.mark.asyncio
async def test_formal_rebase_merges_disjoint_edits_and_preserves_conflicts(context):
    ctx = context
    await ctx.service.get('owner', 'project')
    await ctx.service.save('owner', 'project', DraftSave(base_revision=0, files={'main.tex': 'A\nb\nc\n'}, main_file='main.tex'))
    formal = WorkspaceVersion(id='new-formal', project_id='project', files={'main.tex': 'a\nb\nC\n'}, assets={}, main_file='main.tex', missing_facts=[], source_ids=[])
    ctx.session.add(formal)
    ctx.project.current_version_id = formal.id
    merged = await ctx.service.rebase('owner', 'project', 1)
    assert merged['files']['main.tex'] == 'A\nb\nC\n'
    assert merged['base_version_id'] == formal.id
    assert not merged['conflicts']
    ctx.session.add(WorkspaceVersion(id='overlap', project_id='project', files={'main.tex': 'Z\nb\nC\n'}, assets={}, main_file='main.tex', missing_facts=[], source_ids=[]))
    ctx.project.current_version_id = 'overlap'
    conflict = await ctx.service.rebase('owner', 'project', 2)
    assert conflict['files']['main.tex'] == merged['files']['main.tex']
    assert conflict['conflicts'][0]['incoming'] == 'Z\nb\nC\n'
    with pytest.raises(HTTPException) as error:
        await ctx.service.accept('owner', 'project', DraftAccept(base_revision=3, base_version_id='overlap'))
    assert error.value.status_code == 409
