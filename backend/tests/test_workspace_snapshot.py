"""Old formal disk caches do not gate current draft preparation."""
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.workspaces import service as module
from app.workspaces.drafts import draft_service


@pytest.fixture
def context(monkeypatch, tmp_path):
    monkeypatch.setattr(module.settings, 'workspace_storage_dir', str(tmp_path / 'projects'))
    project = SimpleNamespace(id='p', user_id='owner', current_version_id='v', template_version='t')
    version = SimpleNamespace(id='v', project_id='p', files={'main.tex': 'Database formal text'}, assets={})
    session = SimpleNamespace(get=AsyncMock(return_value=version), scalars=AsyncMock(return_value=[]), scalar=AsyncMock())
    @asynccontextmanager
    async def scope():
        yield session
    monkeypatch.setattr(module, 'session_scope', scope)
    service = module.WorkspaceService()
    service.store_backend = 'postgres'
    service.store = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(value={'user_id': 'owner', 'version_id': 'v'})))
    async def owned(db, user_id, project_id, **kwargs):
        if user_id != 'owner' or project_id != 'p':
            raise HTTPException(404, 'Project not found')
        return project
    service.project = owned
    auth = SimpleNamespace(base_version_id='v', scope={'draft_revision': 5,
        'draft_files': {'template.tex': 'Pinned template'}, 'draft_assets': {}, 'input_manifest': [], 'source_ids': []})
    service._require = AsyncMock(return_value=auth)
    base = module.project_dir('owner', 'p')
    (base / 'tasks' / 'r' / 'inputs').mkdir(parents=True)
    return SimpleNamespace(service=service, session=session, base=base, auth=auth)


@pytest.mark.asyncio
@pytest.mark.parametrize('cache_state', ['missing', 'changed', 'extra'])
async def test_formal_cache_never_blocks_and_is_not_modified(context, cache_state):
    historical = context.base / 'versions' / 'v'
    if cache_state != 'missing':
        historical.mkdir(parents=True)
        (historical / 'main.tex').write_text('Old disk content', encoding='utf-8')
    if cache_state == 'extra':
        (historical / 'extra.txt').write_text('Leave me alone', encoding='utf-8')
    result = await context.service.snapshot('owner', 'p')
    generated = Path(result['formal_dir'])
    assert generated != historical
    assert (generated / 'main.tex').read_text(encoding='utf-8') == 'Database formal text'
    if cache_state == 'missing':
        assert not historical.exists()
    else:
        assert (historical / 'main.tex').read_text(encoding='utf-8') == 'Old disk content'
    # A disposable generated view is rebuilt rather than acting as a gate.
    (generated / 'main.tex').write_text('Stale generated copy', encoding='utf-8')
    await context.service.snapshot('owner', 'p')
    assert (generated / 'main.tex').read_text(encoding='utf-8') == 'Database formal text'


@pytest.mark.asyncio
async def test_authorized_draft_does_not_read_formal_metadata_or_files(context):
    context.session.get.side_effect = AssertionError('Draft preparation must not load formal version')
    result = await context.service.snapshot('owner', 'p', run_id='r')
    assert (Path(result['formal_dir']) / 'template.tex').read_text() == 'Pinned template'
    assert not (context.base / 'versions').exists()
    context.service._require.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('tamper', ['content', 'extra'])
async def test_draft_snapshot_checks_remain(context, tamper):
    result = await context.service.snapshot('owner', 'p', run_id='r')
    folder = Path(result['formal_dir'])
    if tamper == 'content':
        (folder / 'template.tex').write_text('Different pinned text')
    else:
        (folder / 'extra.tex').write_text('Unexpected')
    with pytest.raises(HTTPException) as failure:
        await context.service.snapshot('owner', 'p', run_id='r')
    assert failure.value.status_code == 409
    assert 'Draft snapshot' in failure.value.detail


@pytest.mark.asyncio
async def test_draft_resource_integrity_and_execution_authorization_remain(context, monkeypatch):
    context.auth.scope['draft_assets'] = {'font.ttf': {'sha256': 'a' * 64, 'size_bytes': 4}}
    def corrupt(*args):
        raise HTTPException(409, 'Resource integrity failure')
    monkeypatch.setattr(draft_service, '_asset_data', corrupt)
    with pytest.raises(HTTPException, match='Resource integrity failure'):
        await context.service.snapshot('owner', 'p', run_id='r')
    context.service._require.side_effect = HTTPException(403, 'Approved workspace task required')
    with pytest.raises(HTTPException) as failure:
        await context.service.snapshot('owner', 'p', run_id='r')
    assert failure.value.status_code == 403


@pytest.mark.asyncio
async def test_deterministic_draft_preview_is_owned_and_revision_pinned(context):
    context.session.scalar.return_value = SimpleNamespace(revision=3, base_version_id='old-v',
        files={'template.tex': 'Revision three'}, assets={})
    context.session.get.side_effect = AssertionError('No formal read expected')
    result = await context.service.snapshot('owner', 'p', draft_revision=3)
    assert result['version_id'] == 'old-v'
    assert (Path(result['formal_dir']) / 'template.tex').read_text() == 'Revision three'
    assert context.session.scalar.call_args.args[0].compile().params['revision_1'] == 3
    with pytest.raises(HTTPException) as failure:
        await context.service.snapshot('other', 'p', draft_revision=3)
    assert failure.value.status_code == 404


@pytest.mark.asyncio
async def test_draft_compile_skips_unselected_broken_project_materials(context):
    from app.models.workspace import WorkspaceMaterial
    context.session.scalar.return_value = SimpleNamespace(revision=3, base_version_id='v',
        files={'template.tex': 'Pinned'}, assets={})
    async def scalars(query):
        if query.column_descriptions[0]['entity'] is WorkspaceMaterial:
            params = query.compile().params
            if params.get('id_1') == []:
                return []
            return [SimpleNamespace(id='missing', filename='unselected.pdf', sha256='a' * 64)]
        return []
    context.session.scalars.side_effect = scalars
    result = await context.service.snapshot('owner', 'p', draft_revision=3)
    assert (Path(result['formal_dir']) / 'template.tex').read_text() == 'Pinned'


@pytest.mark.asyncio
async def test_compile_authorization_does_not_implicitly_select_all_paper_sources(context, monkeypatch):
    from app.models.orm import Run
    from app.models.workspace import WorkspaceTaskAuthorization, WorkspaceSource
    from unittest.mock import Mock
    monkeypatch.setattr(module.settings, 'sandbox_user_enabled', False)
    run = SimpleNamespace(user_id='owner', input_json={'project_id': 'p', 'draft_revision': 3, 'draft_base_version_id': 'v'})
    draft = SimpleNamespace(id='d3', revision=3, base_version_id='v', main_file='template.tex',
        files={'template.tex': 'Pinned'}, assets={})
    context.session.get.side_effect = lambda model, key: run if model is Run else None
    context.session.scalar.return_value = draft
    async def scoped_sources(query):
        if query.column_descriptions[0]['entity'] is WorkspaceSource:
            assert query.compile().params.get('id_1') == [], 'Compilation must not select unrelated project papers'
        return []
    context.session.scalars.side_effect = scoped_sources
    context.session.add = Mock()
    context.session.flush = AsyncMock()
    context.service.sources_valid = AsyncMock()
    context.service.log = AsyncMock()
    result = await context.service.create_task_authorization('owner', 'p', 'r', 'compile', target_path='template.tex')
    assert result['scope']['source_ids'] == []
    assert result['scope']['input_manifest'] == []


@pytest.mark.asyncio
async def test_deterministic_compiler_prepares_its_selected_draft(monkeypatch):
    from app.workspaces import compilation
    from app.agent.sandbox import sandbox_manager
    snapshot = {'revision': 3, 'base_version_id': 'v', 'files': {'template.tex': 'Pinned'}, 'assets': {}}
    monkeypatch.setattr(draft_service, 'get_revision', AsyncMock(return_value=snapshot))
    prepare = AsyncMock(return_value={'formal_dir': 'test-only'})
    monkeypatch.setattr(module.workspace_service, 'snapshot', prepare)
    @asynccontextmanager
    async def task(*args, **kwargs):
        yield
    monkeypatch.setattr(sandbox_manager, 'task', task)
    compiler = AsyncMock(return_value={'compile': {'exit_code': 0}})
    monkeypatch.setattr(compilation, 'compile_snapshot', compiler)
    run = SimpleNamespace(id='r', user_id='owner', thread_id='thread',
        input_json={'project_id': 'p', 'draft_revision': 3, 'main_file': 'template.tex'})
    await compilation.compilation_service.execute(run, SimpleNamespace(emit=AsyncMock()))
    prepare.assert_awaited_once_with('owner', 'p', draft_revision=3)
    assert compiler.call_args.kwargs['main_file'] == 'template.tex'
