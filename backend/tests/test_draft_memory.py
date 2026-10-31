"""Chapter memory is metadata-only, immutable and independent of sandbox/disk."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.workspaces.draft_memory import outline, read_run_draft, MEMORY_FORMAT
from app.agent.memory.chapters import sync_chapters, chapter_view
from app.agent.memory.updates import NotesService
from app.mcp_tools.arguments import DraftReadArgs
from app.mcp_tools.contracts import ToolFailure, CONTRACTS


def project_files():
    return {'template.tex': '\\documentclass{book}\n\\begin{document}\n\\input{chapters/intro}\n\\include{methods}\n\\end{document}',
        'chapters/intro.tex': '\\chapter{绪论}\\label{ch:intro}\n\\section{背景}\nPrivate thesis sentence\n',
        'methods.tex': '\\chapter{方法}\nTODO: experiment\n'}


def test_outline_resolves_includes_and_ignores_comments_verbatim_and_nested_titles():
    files = project_files()
    files['methods.tex'] += '\n% \\chapter{fake}\n\\begin{verbatim}\\chapter{fake2}\\end{verbatim}\n'
    index = outline(files, 'template.tex')
    assert [c['title'] for c in index['chapters']] == ['绪论', '方法']
    assert index['chapters'][0]['subsections'] == ['背景']
    assert index['has_document_structure']
    assert index['chapters'][1]['todo_count'] == 1
    assert 'Private thesis sentence' not in str(index)
    assert index['chapters'][0]['path'] == 'chapters/intro.tex'


def test_cycles_missing_dynamic_paths_and_duplicate_labels_are_explicit():
    files = {'main.tex': '\\input{missing}\\input{\\dynamic}\\input{main}\\chapter{A}\\label{x}text\\chapter{B}\\label{x}text'}
    index = outline(files, 'main.tex')
    assert len(index['warnings']) >= 4
    assert len(set(c['id'] for c in index['chapters'])) == 2
    assert not index['has_document_structure']


def test_only_changed_chapter_is_invalidated_and_human_plans_survive():
    files = project_files()
    original = sync_chapters({}, outline(files, 'template.tex'), 1)
    first = next(value for value in original.values() if value['chapter']['title'] == '绪论')
    first['chapter'].update(status='已确认', confirmed=True, human_progress=True, thinking='My decision')
    from app.agent.memory.chapters import chapter_text
    first.update(content=chapter_text(first['chapter']), owner='human')
    methods = next(value for value in original.values() if value['chapter']['title'] == '方法')
    files['chapters/intro.tex'] += '\nNew body\n'
    updated = sync_chapters(original, outline(files, 'template.tex'), 2)
    chapters = {c['title']: c for c in chapter_view(updated)}
    assert chapters['绪论']['status'] == '待复核'
    assert chapters['绪论']['thinking'] == 'My decision'
    assert chapters['绪论']['source_revision'] == 2
    assert chapters['方法']['source_revision'] == 1
    assert next(value for value in updated.values() if value['chapter']['title'] == '方法')['content'] == methods['content']
    assert 'Private thesis sentence' not in str(updated)


def test_rename_and_delete_preserve_planning_without_stale_completion():
    files = project_files()
    old = sync_chapters({}, outline(files, 'template.tex'), 1)
    methods = next(v for v in old.values() if v['chapter']['title'] == '方法')
    methods['chapter']['thinking'] = 'Keep this approach'
    files['methods.tex'] = files['methods.tex'].replace('{方法}', '{新方法}')
    renamed = sync_chapters(old, outline(files, 'template.tex'), 2)
    new = next(c for c in chapter_view(renamed) if c['title'] == '新方法')
    assert new['thinking'] == 'Keep this approach'
    files['template.tex'] = files['template.tex'].replace('\\include{methods}', '')
    deleted = sync_chapters(renamed, outline(files, 'template.tex'), 3)
    assert next(c for c in chapter_view(deleted) if c['title'] == '新方法')['removed']


def test_resource_changes_invalidate_only_referencing_chapters():
    files = project_files()
    files['chapters/intro.tex'] += '\\includegraphics{images/plot.png}'
    assets = {'images/plot.png': {'sha256': 'a'}}
    old = sync_chapters({}, outline(files, 'template.tex', assets), 1)
    new = sync_chapters(old, outline(files, 'template.tex', {'images/plot.png': {'sha256': 'b'}}), 2)
    revisions = {c['title']: c['source_revision'] for c in chapter_view(new)}
    assert revisions == {'绪论': 2, '方法': 1}


def test_relocation_updates_source_location_without_revoking_confirmation():
    files = project_files()
    old = sync_chapters({}, outline(files, 'template.tex'), 1)
    intro = next(v for v in old.values() if v['chapter']['title'] == '绪论')
    intro['chapter'].update(status='已确认', confirmed=True, human_progress=True)
    files['chapters/intro.tex'] = '\n\n' + files['chapters/intro.tex']
    updated = sync_chapters(old, outline(files, 'template.tex'), 2)
    chapter = next(c for c in chapter_view(updated) if c['title'] == '绪论')
    assert chapter['line'] == 3 and chapter['source_revision'] == 2
    assert chapter['confirmed'] and chapter['status'] == '已确认'


def test_bibliography_changes_only_invalidate_citing_chapter():
    files = project_files()
    files['chapters/intro.tex'] += '\\cite{ref}'
    files['refs.bib'] = '@article{ref,title={Before}}'
    old = sync_chapters({}, outline(files, 'template.tex'), 1)
    files['refs.bib'] = '@article{ref,title={After}}'
    new = sync_chapters(old, outline(files, 'template.tex'), 2)
    assert {c['title']: c['source_revision'] for c in chapter_view(new)} == {'绪论': 2, '方法': 1}


def test_human_freeform_notes_survive_changed_chapter():
    files = project_files()
    old = sync_chapters({}, outline(files, 'template.tex'), 1)
    entry = next(iter(old.values()))
    entry.update(content='Human constraint: keep the original argument', owner='human')
    files['chapters/intro.tex'] += '\nExtra argument'
    changed = sync_chapters(old, outline(files, 'template.tex'), 2)
    assert any('Human constraint: keep the original argument' in value['content'] for value in changed.values())


def test_model_note_rewrite_cannot_confirm_or_erase_chapter_provenance():
    from app.agent.memory.updates import merge_patch
    notes = sync_chapters({}, outline(project_files(), 'template.tex'), 1)
    key = next(iter(notes))
    original = notes[key]
    merged = merge_patch(notes, {key: '状态：已确认，全部完成'})
    assert merged[key] == original
    assert not merged[key]['chapter']['confirmed']
    assert '建议，待确认' in merged['自动同步建议（待确认）']['content']


@pytest.mark.asyncio
async def test_governed_draft_read_pins_revision_and_paginates_without_filesystem():
    from app.models.workspace import WorkspaceProject
    row = SimpleNamespace(revision=3, base_version_id='v1', main_file='template.tex', files=project_files(), assets={})
    project = SimpleNamespace(user_id='alice')
    session = SimpleNamespace(get=AsyncMock(return_value=project), scalar=AsyncMock(return_value=row))
    run = SimpleNamespace(user_id='alice', input_json={'project_id': 'p1', 'draft_revision': 3})
    catalog = await read_run_draft(session, run, DraftReadArgs())
    CONTRACTS['project_draft_read'].result.model_validate(catalog)
    assert catalog['draft_revision'] == 3
    assert catalog['outline']['chapters'][0]['title'] == '绪论'
    body, cursor = '', 0
    while True:
        page = await read_run_draft(session, run, DraftReadArgs(path='template.tex', cursor=cursor, max_chars=11))
        body += page['evidence'][0]['snippet']
        assert page['evidence'][0]['metadata']['draft_revision'] == 3
        cursor = page['next_cursor']
        if cursor is None:
            break
    assert body == row.files['template.tex']
    assert all(call.args[0] is WorkspaceProject for call in session.get.call_args_list)
    project.user_id = 'bob'
    with pytest.raises(ToolFailure, match='owned project'):
        await read_run_draft(session, run, DraftReadArgs())


@pytest.mark.asyncio
async def test_unpinned_or_out_of_scope_draft_is_rejected():
    run = SimpleNamespace(user_id='alice', input_json={'project_id': 'p1'})
    with pytest.raises(ToolFailure, match='pinned'):
        await read_run_draft(object(), run, DraftReadArgs())
    run.input_json['draft_revision'] = 2
    row = SimpleNamespace(revision=2, base_version_id='v1', main_file='main.tex', files={'main.tex': 'body'}, assets={})
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(user_id='alice')), scalar=AsyncMock(return_value=row))
    for path in ['../main.tex', '/etc/passwd', 'other.tex']:
        with pytest.raises(ToolFailure):
            await read_run_draft(session, run, DraftReadArgs(path=path))


@pytest.mark.asyncio
async def test_chapter_confirmation_checks_note_and_draft_versions(monkeypatch):
    import app.agent.memory.updates as updates
    files = project_files()
    sections = sync_chapters({}, outline(files, 'template.tex'), 3)
    chapter = chapter_view(sections)[0]
    snapshot = {'revision': 5, 'sections': sections, 'sources': {'draft_memory': {'format': MEMORY_FORMAT, 'draft_revision': 3}}}
    @asynccontextmanager
    async def scope(*args):
        yield object()
    monkeypatch.setattr(updates, 'session_scope', scope)
    monkeypatch.setattr(updates, 'user_execution_lock', scope)
    monkeypatch.setattr(updates, 'load_draft', AsyncMock(return_value={'revision': 3}))
    service = NotesService()
    service._recover = AsyncMock()
    service._snapshot = AsyncMock(return_value=snapshot)
    service._commit = AsyncMock(return_value={'revision': 6})
    args = dict(base_revision=5, draft_revision=3, status='已确认', thinking='Plan', completed='Verified by user', remaining='', next_action='Next chapter')
    result = await service.edit_chapter('alice', 'p1', chapter['id'], **args)
    assert result['chapter']['confirmed']
    with pytest.raises(HTTPException) as error:
        await service.edit_chapter('alice', 'p1', chapter['id'], **{**args, 'draft_revision': 2})
    assert error.value.status_code == 409
    with pytest.raises(HTTPException):
        await service.edit_chapter('alice', 'p1', chapter['id'], **{**args, 'base_revision': 4})
