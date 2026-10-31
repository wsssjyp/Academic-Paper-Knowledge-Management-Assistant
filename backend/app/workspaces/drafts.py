"""Immutable project drafts, safe imports and explicit candidate merges."""
from __future__ import annotations
import hashlib
import io
import mimetypes
import stat
import zipfile
from difflib import SequenceMatcher
from pathlib import PurePosixPath
from fastapi import HTTPException
from sqlalchemy import select
from app.db import session_scope
from app.models.orm import new_id
from app.models.workspace import WorkspaceDraft, WorkspaceDraftRevision, WorkspaceImport, WorkspaceVersion, WorkspaceCandidate, WorkspaceTaskAuthorization
from app.workspaces.service import workspace_service, safe_path, project_dir, checked_dir, serialize
from app.workspaces.latex_fonts import FONT_TYPES, normalize_font_references
from app.workspaces.templates import TEMPLATE_FILES

TEXT_TYPES = {'.tex', '.bib', '.cls', '.sty', '.bst', '.txt', '.md'}
ASSET_TYPES = {'.png', '.jpg', '.jpeg', '.pdf'} | FONT_TYPES
MAX_ARCHIVE = 50 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
MAX_FILES = 500


def replaceable_defaults(draft):
    return sorted(path for path, content in draft.files.items()
        if path in TEMPLATE_FILES and content == TEMPLATE_FILES[path]) if not draft.candidate_ids and not draft.conflicts else []


def validate_files(files, assets, main_file):
    if len(files) + len(assets) > MAX_FILES:
        raise HTTPException(413, 'Too many project files')
    total = 0
    paths = set()
    all_paths = list(files) + list(assets)
    normalized = {p.casefold() for p in all_paths}
    if len(normalized) != len(all_paths) or any('/'.join(p.split('/')[:i]).casefold() in normalized for p in all_paths for i in range(1, len(p.split('/')))):
        raise HTTPException(422, 'Colliding project paths')
    for path, content in files.items():
        safe_path(path)
        if PurePosixPath(path).suffix.lower() not in TEXT_TYPES or not isinstance(content, str):
            raise HTTPException(422, 'Unsupported text file')
        total += len(content.encode('utf-8'))
        paths.add(path)
    for path, entry in assets.items():
        safe_path(path)
        if path in paths or PurePosixPath(path).suffix.lower() not in ASSET_TYPES:
            raise HTTPException(422, 'Invalid resource path')
        digest = entry.get('sha256', '')
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise HTTPException(422, 'Invalid resource hash')
        size = entry.get('size_bytes', 0)
        if not isinstance(size, int) or size < 0:
            raise HTTPException(422, 'Invalid resource size')
        total += size
    if total > MAX_TOTAL:
        raise HTTPException(413, 'Project exceeds uncompressed capacity')
    tex = [path for path in files if path.lower().endswith('.tex')]
    if tex and (main_file not in tex):
        raise HTTPException(422, 'Select the main .tex file')
    if main_file and main_file not in tex:
        raise HTTPException(422, 'Main file does not exist')


def merge_text(base, current, incoming):
    """Merge disjoint line edits; overlapping edits require explicit resolution."""
    if current == base or current == incoming:
        return incoming, False
    if incoming == base:
        return current, False
    original = base.splitlines(keepends=True)
    def edits(value):
        lines = value.splitlines(keepends=True)
        return [(i, j, lines[a:b]) for tag, i, j, a, b in SequenceMatcher(None, original, lines, autojunk=False).get_opcodes() if tag != 'equal']
    ours, theirs = edits(current), edits(incoming)
    def overlaps(a, b):
        i, j, _ = a
        x, y, _ = b
        if i == j and x == y:
            return i == x
        if i == j:
            return x <= i < y
        if x == y:
            return i <= x < j
        return max(i, x) < min(j, y)
    if any(overlaps(a, b) and a != b for a in ours for b in theirs):
        return current, True
    combined = ours + [edit for edit in theirs if edit not in ours]
    for i, j, replacement in sorted(combined, key=lambda e: (e[0], e[1]), reverse=True):
        original[i:j] = replacement
    return ''.join(original), False


class DraftService:
    async def _current(self, session, project):
        head = await session.get(WorkspaceDraft, project.id)
        if head is None:
            head = WorkspaceDraft(project_id=project.id, revision=0)
            session.add(head)
            version = await session.get(WorkspaceVersion, project.current_version_id)
            files = dict(version.files)
            main = version.main_file or ('main.tex' if 'main.tex' in files else next((p for p in files if p.endswith('.tex')), None))
            row = WorkspaceDraftRevision(id=new_id(), project_id=project.id, revision=0,
                base_version_id=version.id, files=files, assets=version.assets or {}, main_file=main,
                candidate_ids=[], conflicts=[])
            session.add(row)
            await session.flush()
            return head, row
        row = await session.scalar(select(WorkspaceDraftRevision).where(WorkspaceDraftRevision.project_id == project.id, WorkspaceDraftRevision.revision == head.revision))
        return head, row

    def _result(self, row):
        result = serialize(row)
        result['revision_id'] = row.id
        return result

    def _check(self, row, revision):
        if row.revision != revision:
            raise HTTPException(409, {'message': 'Draft revision changed', 'current_revision': row.revision})

    async def _append(self, session, project, head, old, **changes):
        values = {key: getattr(old, key) for key in ('base_version_id', 'files', 'assets', 'main_file', 'candidate_ids', 'conflicts')}
        values.update(changes)
        row = WorkspaceDraftRevision(id=new_id(), project_id=old.project_id, revision=old.revision + 1, **values)
        session.add(row)
        head.revision = row.revision
        await session.flush()
        await workspace_service.log(session, project, 'draft_updated', revision=row.revision,
            base_version_id=row.base_version_id, main_file=row.main_file)
        return row

    async def get(self, user_id, project_id):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id)
            head = await session.get(WorkspaceDraft, project.id)
            if head is not None:
                # Revisions are immutable: a concurrent save may advance the head,
                # but the revision observed here remains a consistent snapshot.
                row = await session.scalar(select(WorkspaceDraftRevision).where(
                    WorkspaceDraftRevision.project_id == project.id,
                    WorkspaceDraftRevision.revision == head.revision))
                return self._result(row)
            # Initialization only inserts DB rows. Serialize with project writers
            # and other initializers, without waiting for sandbox RPC/user locks.
            project = await workspace_service.project(session, user_id, project_id, row_lock=True)
            _, row = await self._current(session, project)
            return self._result(row)

    async def get_revision(self, user_id, project_id, revision):
        async with session_scope() as session:
            await workspace_service.project(session, user_id, project_id)
            row = await session.scalar(select(WorkspaceDraftRevision).where(WorkspaceDraftRevision.project_id == project_id, WorkspaceDraftRevision.revision == revision))
            if row is None:
                raise HTTPException(404, 'Draft revision not found')
            return self._result(row)

    async def save(self, user_id, project_id, payload):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, payload.base_revision)
            assets = old.assets if payload.assets is None else payload.assets
            candidate_ids = old.candidate_ids if payload.candidate_ids is None else payload.candidate_ids
            if set(candidate_ids) != set(old.candidate_ids):
                raise HTTPException(422, 'Candidate provenance can change only through merge, accept or discard')
            candidate_ids = old.candidate_ids
            validate_files(payload.files, assets, payload.main_file)
            for entry in assets.values():
                self._asset_data(user_id, project_id, entry['sha256'], entry['size_bytes'])
            row = await self._append(session, project, head, old, files=payload.files, assets=assets,
                main_file=payload.main_file, candidate_ids=candidate_ids, conflicts=[])
            return self._result(row)

    async def discard(self, user_id, project_id, revision):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, revision)
            candidates = await session.scalars(select(WorkspaceCandidate).where(
                WorkspaceCandidate.project_id == project_id,
                WorkspaceCandidate.id.in_(old.candidate_ids)).with_for_update())
            for candidate in candidates:
                if candidate.status == 'pending':
                    candidate.status = 'rejected'
                    await workspace_service.log(session, project, 'candidate_rejected',
                        candidate_id=candidate.id, run_id=candidate.run_id,
                        version_id=candidate.base_version_id, path=candidate.path,
                        reason='draft_discarded')
            version = await session.get(WorkspaceVersion, project.current_version_id)
            main = version.main_file or ('main.tex' if 'main.tex' in version.files else next((p for p in version.files if p.endswith('.tex')), None))
            row = await self._append(session, project, head, old, files=version.files, assets=version.assets or {},
                base_version_id=version.id, main_file=main, candidate_ids=[], conflicts=[])
            await workspace_service.log(session, project, 'draft_discarded', revision=row.revision)
            return self._result(row)

    async def rebase(self, user_id, project_id, revision):
        """Merge newer formal text into a saved draft without overwriting edits."""
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, revision)
            if old.base_version_id == project.current_version_id:
                return self._result(old)
            base = await session.get(WorkspaceVersion, old.base_version_id)
            formal = await session.get(WorkspaceVersion, project.current_version_id)
            files, assets, conflicts = dict(old.files), dict(old.assets), list(old.conflicts)
            for path in set(base.files) | set(formal.files) | set(old.files):
                before, ours, theirs = base.files.get(path), old.files.get(path), formal.files.get(path)
                if ours == before:
                    if theirs is None:
                        files.pop(path, None)
                    else:
                        files[path] = theirs
                elif theirs != before and ours != theirs:
                    merged, conflict = merge_text(before or '', ours or '', theirs or '')
                    if ours is None or theirs is None:
                        conflict = True
                    if conflict:
                        conflicts.append({'path': path, 'candidate_id': 'formal',
                            'base': before or '', 'current': ours or '', 'incoming': theirs or ''})
                    else:
                        files[path] = merged
            for path in set(base.assets or {}) | set(formal.assets or {}) | set(old.assets):
                before, ours, theirs = (base.assets or {}).get(path), old.assets.get(path), (formal.assets or {}).get(path)
                if ours == before:
                    if theirs is None:
                        assets.pop(path, None)
                    else:
                        assets[path] = theirs
                elif theirs != before and ours != theirs:
                    raise HTTPException(409, {'message': 'Resource changed in both versions; resolve the resource before rebasing', 'path': path})
            main_file = formal.main_file if old.main_file == base.main_file else old.main_file
            if main_file not in files:
                main_file = next((p for p in files if p.endswith('.tex')), None)
            validate_files(files, assets, main_file)
            row = await self._append(session, project, head, old, files=files, assets=assets,
                main_file=main_file, base_version_id=formal.id, conflicts=conflicts)
            return self._result(row)

    async def accept(self, user_id, project_id, payload):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, payload.base_revision)
            if project.current_version_id != payload.base_version_id or old.base_version_id != payload.base_version_id:
                raise HTTPException(409, 'Formal base version changed; merge before accepting')
            if old.conflicts:
                raise HTTPException(409, 'Resolve candidate conflicts before accepting')
            candidates = list(await session.scalars(select(WorkspaceCandidate).where(WorkspaceCandidate.project_id == project_id, WorkspaceCandidate.id.in_(old.candidate_ids)).with_for_update()))
            if any(c.status != 'pending' for c in candidates):
                raise HTTPException(409, 'Candidate already decided')
            base = await session.get(WorkspaceVersion, old.base_version_id)
            version = await workspace_service.new_version(session, project, old.files, 'draft_accept',
                missing_facts=list(dict.fromkeys(base.missing_facts + [f for c in candidates for f in c.missing_facts])),
                source_ids=list(dict.fromkeys(base.source_ids + [s for c in candidates for s in c.source_ids])),
                assets=old.assets, main_file=old.main_file)
            for candidate in candidates:
                candidate.status = 'accepted'
                await workspace_service.log(session, project, 'candidate_accepted', candidate_id=candidate.id, run_id=candidate.run_id, version_id=version.id, path=candidate.path)
            row = await self._append(session, project, head, old, base_version_id=version.id, candidate_ids=[], conflicts=[])
            result = {'version_id': version.id, 'draft': self._result(row)}
        await workspace_service.sync_store(user_id, project_id)
        return result

    async def merge_candidate(self, user_id, project_id, payload):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, payload.base_revision)
            candidate = await session.get(WorkspaceCandidate, payload.candidate_id)
            if candidate is None or candidate.project_id != project_id:
                raise HTTPException(404, 'Candidate not found')
            if candidate.status != 'pending':
                raise HTTPException(409, 'Candidate already decided')
            if candidate.id in old.candidate_ids:
                return self._result(old)
            base_version = await session.get(WorkspaceVersion, candidate.base_version_id)
            base_files = base_version.files
            if candidate.run_id:
                auth = await session.get(WorkspaceTaskAuthorization, candidate.run_id)
                if auth and 'draft_files' in auth.scope:
                    base_files = auth.scope['draft_files']
            path = candidate.path
            current = old.files.get(path, '')
            merged, conflict = merge_text(base_files.get(path, ''), current, candidate.content)
            # A deletion against a modified candidate must also be resolved explicitly.
            conflict = conflict or (path in base_files and path not in old.files and candidate.content != base_files[path])
            files = dict(old.files)
            conflicts = list(old.conflicts)
            if conflict:
                conflicts.append({'path': path, 'candidate_id': candidate.id, 'base': base_files.get(path, ''), 'current': current, 'incoming': candidate.content})
            else:
                files[path] = merged
            row = await self._append(session, project, head, old, files=files, conflicts=conflicts, candidate_ids=[*old.candidate_ids, candidate.id])
            return self._result(row)

    def _asset_data(self, user_id, project_id, digest, expected_size=None):
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise HTTPException(422, 'Invalid resource hash')
        path = checked_dir(project_dir(user_id, project_id) / 'assets', create=False) / digest
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, 'Resource not found')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest or (expected_size is not None and len(data) != expected_size):
            raise HTTPException(409, 'Resource integrity failure')
        return data

    async def asset_bytes(self, user_id, project_id, digest):
        async with session_scope() as session:
            await workspace_service.project(session, user_id, project_id)
        return self._asset_data(user_id, project_id, digest)

    async def preflight(self, user_id, project_id, uploads):
        entries, size = {}, 0
        def add(path, data):
            nonlocal size
            if len(entries) >= MAX_FILES:
                raise HTTPException(413, 'Too many project files')
            safe_path(path)
            if path.casefold() in {p.casefold() for p in entries}:
                raise HTTPException(422, 'Duplicate import path')
            if PurePosixPath(path).suffix.lower() not in TEXT_TYPES | ASSET_TYPES:
                raise HTTPException(422, 'Unsupported project file type')
            size += len(data)
            if size > MAX_TOTAL:
                raise HTTPException(413, 'Import exceeds uncompressed capacity')
            entries[path] = data
        for upload in uploads:
            data = await upload.read(MAX_ARCHIVE + 1)
            if len(data) > MAX_ARCHIVE:
                raise HTTPException(413, 'Upload exceeds 50 MiB')
            name = upload.filename or ''
            if name.lower().endswith('.zip'):
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as archive:
                        if len(archive.infolist()) > MAX_FILES:
                            raise HTTPException(413, 'Too many ZIP entries')
                        for info in archive.infolist():
                            if info.orig_filename != info.filename or '\x00' in info.orig_filename:
                                raise HTTPException(422, 'Invalid ZIP path')
                            mode = info.external_attr >> 16
                            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                                raise HTTPException(422, 'Links and special ZIP entries are forbidden')
                            if info.is_dir():
                                safe_path(info.filename.rstrip('/'))
                                continue
                            if info.file_size > MAX_TOTAL - size:
                                raise HTTPException(413, 'Import exceeds uncompressed capacity')
                            with archive.open(info) as member:
                                contents = member.read(MAX_TOTAL - size + 1)
                            add(info.filename, contents)
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, ValueError) as exc:
                    raise HTTPException(422, 'Invalid or unsupported ZIP') from exc
            else:
                add(name, data)
        if not entries:
            raise HTTPException(422, 'Import has no files')
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            _, draft = await self._current(session, project)
            files, assets = {}, {}
            folder = checked_dir(project_dir(user_id, project_id) / 'assets')
            for path, data in entries.items():
                if PurePosixPath(path).suffix.lower() in TEXT_TYPES:
                    try:
                        files[path] = data.decode('utf-8-sig')
                    except UnicodeDecodeError as exc:
                        raise HTTPException(422, 'Text imports must use UTF-8') from exc
                else:
                    digest = hashlib.sha256(data).hexdigest()
                    target = folder / digest
                    if target.exists():
                        self._asset_data(user_id, project_id, digest, len(data))
                    else:
                        with target.open('xb') as handle:
                            handle.write(data)
                    assets[path] = {'sha256': digest, 'size_bytes': len(data), 'media_type': mimetypes.guess_type(path)[0] or 'application/octet-stream'}
            files, font_corrections = normalize_font_references(files, assets)
            row = WorkspaceImport(id=new_id(), project_id=project_id, files=files, assets=assets, status="pending")
            session.add(row)
            await session.flush()
            return {'import_id': row.id, 'files': [{'path': p, 'kind': 'text' if p in files else 'asset', 'size_bytes': len(d), 'overwrite': p in draft.files or p in draft.assets} for p, d in entries.items()],
                'tex_files': [p for p in files if p.lower().endswith('.tex')], 'requires_main_file': len([p for p in files if p.lower().endswith('.tex')]) > 1,
                'font_corrections': font_corrections,
                'replaceable_defaults': replaceable_defaults(draft) if any(p.lower().endswith('.tex') for p in files) else []}

    async def confirm_import(self, user_id, project_id, import_id, payload):
        async with session_scope() as session:
            project = await workspace_service.project(session, user_id, project_id, lock=True)
            head, old = await self._current(session, project)
            self._check(old, payload.base_revision)
            batch = await session.get(WorkspaceImport, import_id)
            if batch is None or batch.project_id != project_id:
                raise HTTPException(404, 'Import not found')
            if batch.status != 'pending':
                raise HTTPException(409, 'Import already confirmed')
            imported = set(batch.files) | set(batch.assets)
            defaults = set(replaceable_defaults(old)) if payload.replace_defaults else set()
            if payload.replace_defaults and (not payload.main_file or payload.main_file not in batch.files or not payload.main_file.lower().endswith('.tex')):
                raise HTTPException(422, 'Select an imported main .tex file to replace the default template')
            overlap = imported & (set(old.files) | set(old.assets))
            if overlap and not payload.overwrite:
                raise HTTPException(409, {'message': 'Confirm file overwrite', 'paths': sorted(overlap)})
            files = {p: c for p, c in old.files.items() if p not in imported and p not in defaults} | batch.files
            assets = {p: c for p, c in old.assets.items() if p not in imported} | batch.assets
            imported_tex = [p for p in batch.files if p.lower().endswith('.tex')]
            if len(imported_tex) > 1 and not payload.main_file:
                raise HTTPException(422, 'Select main file for multi-tex import')
            main = payload.main_file or (imported_tex[0] if len(imported_tex) == 1 else old.main_file)
            validate_files(files, assets, main)
            row = await self._append(session, project, head, old, files=files, assets=assets, main_file=main)
            batch.status = 'confirmed'
            await workspace_service.log(session, project, 'draft_imported', import_id=batch.id, revision=row.revision,
                removed_defaults=sorted(defaults - imported))
            return self._result(row)


draft_service = DraftService()
