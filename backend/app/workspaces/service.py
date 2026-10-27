"""Ownership, immutable snapshots and cross-process serialization for writing."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path, PurePosixPath
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import timedelta
from typing import Any
from fastapi import HTTPException
from sqlalchemy import select, text
from app.config import settings
from app.db import session_factory, session_scope, lease_session_factory, await_db_cleanup
from app.models.orm import Run, Paper, Upload, new_id, utcnow
from app.models.workspace import (WorkspaceProject, WorkspaceVersion, WorkspaceMaterial,
    WorkspaceSource, WorkspaceCandidate, WorkspaceTaskAuthorization, WorkspaceOperation)
from app.workspaces.templates import TEMPLATE_FILES, TEMPLATE_VERSION

_held: ContextVar[frozenset[str]] = ContextVar("workspace_user_locks", default=frozenset())
MATERIAL_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv", ".xlsx", ".json", ".tex", ".bib", ".png", ".jpg", ".jpeg"}
FORMAL_EXTENSIONS = {".tex", ".bib", ".cls", ".sty", ".bst", ".txt", ".md", ".json", ".csv"}

def lock_key(user_id: str) -> int:
    return int.from_bytes(hashlib.sha256(("workspace:" + user_id).encode()).digest()[:8], "big", signed=True)

@asynccontextmanager
async def user_execution_lock(user_id: str):
    if user_id in _held.get():
        yield
        return
    async with lease_session_factory() as session:
        await session.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_key(user_id)})
        token = _held.set(_held.get() | {user_id})
        try:
            yield
        finally:
            _held.reset(token)
            await await_db_cleanup(session.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key(user_id)}))

async def transaction_lock(session, user_id):
    if user_id not in _held.get():
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key(user_id)})

def safe_path(value: str, *, formal=False) -> str:
    path = PurePosixPath(value)
    if not value or "\x00" in value or "" in value.split("/") or "\\" in value or ":" in value or path.is_absolute() or any(p in {".", ".."} for p in value.split("/")) or len(value) > 300:
        raise HTTPException(422, "Invalid relative workspace path")
    if formal and path.suffix.lower() not in FORMAL_EXTENSIONS:
        raise HTTPException(422, "Unsupported editable file type")
    return str(path)

def checked_dir(path: Path, *, create=True) -> Path:
    root = Path(getattr(settings, "workspace_storage_dir", "workspace_storage/projects")).absolute()
    absolute = path.absolute()
    if not absolute.is_relative_to(root):
        raise HTTPException(422, "Workspace path escapes storage")
    for item in (absolute, *absolute.parents):
        if item.is_symlink():
            raise HTTPException(409, "Symlink in workspace storage")
        if item == root:
            break
    if create:
        absolute.mkdir(parents=True, exist_ok=True)
    return absolute

def project_dir(user_id, project_id):
    # User ids need not be safe filenames (including historical default_user).
    owner = hashlib.sha256(user_id.encode()).hexdigest()
    return checked_dir(Path(getattr(settings, "workspace_storage_dir", "workspace_storage/projects")) / owner / project_id)

def serialize(row):
    return {column.key: getattr(row, column.key) for column in row.__table__.columns}

class WorkspaceService:
    def __init__(self):
        self.store = None
        self.store_backend = None

    def bind_store(self, store, *, backend=None):
        self.store = store
        self.store_backend = backend

    async def project(self, session, user_id, project_id, *, lock=False, row_lock=False):
        if lock:
            await transaction_lock(session, user_id)
        query = select(WorkspaceProject).where(WorkspaceProject.id == project_id, WorkspaceProject.user_id == user_id)
        if lock or row_lock:
            query = query.with_for_update()
        row = await session.scalar(query)
        if row is None:
            raise HTTPException(404, "Workspace project not found")
        return row

    async def log(self, session, project, kind, **details):
        operation = WorkspaceOperation(id=new_id(), user_id=project.user_id, project_id=project.id, kind=kind, details=details)
        session.add(operation)
        if kind in {"template", "manual_edit", "candidate_created", "candidate_accept", "candidate_accepted", "candidate_rejected", "restore", "draft_updated", "draft_accept"}:
            from app.repositories.memory_updates import register_event
            await register_event(session, user_id=project.user_id, project_id=project.id,
                source_event_id=f"workspace:{operation.id}", sources={"kind": kind,
                    "workspace_operation_id": operation.id, **details})

    async def new_version(self, session, project, files, reason, *, missing_facts=None, source_ids=None, assets=None, main_file=None):
        row = WorkspaceVersion(id=new_id(), project_id=project.id, parent_id=project.current_version_id,
            files=files, reason=reason, missing_facts=missing_facts or [], source_ids=source_ids or [], assets=assets or {}, main_file=main_file)
        # Each unique version has its own exclusive files. Failed DB commits can leave
        # unreferenced directories, never alter an existing formal version.
        folder = checked_dir(project_dir(project.user_id, project.id) / "versions" / row.id)
        for filename, content in files.items():
            target = folder / safe_path(filename, formal=True)
            checked_dir(target.parent)
            with target.open("x", encoding="utf-8") as handle:
                handle.write(content)
        if assets:
            from app.workspaces.drafts import draft_service
            for filename, entry in assets.items():
                target = folder / safe_path(filename)
                checked_dir(target.parent)
                data = draft_service._asset_data(project.user_id, project.id, entry["sha256"], entry["size_bytes"])
                with target.open("xb") as handle:
                    handle.write(data)
        session.add(row)
        project.current_version_id = row.id
        await self.log(session, project, reason, version_id=row.id, base_version_id=row.parent_id)
        await session.flush()
        return row

    async def create_project(self, user_id, name):
        if not name.strip():
            raise HTTPException(422, "Project name is required")
        if not name.strip():
            raise HTTPException(422, "Project name must not be blank")
        async with session_scope() as session:
            await transaction_lock(session, user_id)
            row = WorkspaceProject(id=new_id(), user_id=user_id, name=name.strip(), template_version=TEMPLATE_VERSION)
            session.add(row)
            await session.flush()
            await self.new_version(session, row, TEMPLATE_FILES.copy(), "template", missing_facts=["作者信息", "研究背景和来源", "学校当前模板、封面、扉页、声明及字体核对"])
            result = serialize(row)
        await self.sync_store(user_id, result["id"])
        return result

    async def sync_store(self, user_id, project_id):
        if self.store is None or self.store_backend != "postgres":
            return
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            await self.store.aput(("workspaces", user_id), project_id, {"user_id": user_id,
                "project_id": project_id, "version_id": project.current_version_id})
            await self.log(session, project, "store_reconciled", version_id=project.current_version_id)

    async def list_projects(self, user_id):
        async with session_scope() as session:
            rows = await session.scalars(select(WorkspaceProject).where(WorkspaceProject.user_id == user_id).order_by(WorkspaceProject.created_at.desc()))
            return [serialize(row) for row in rows]

    async def get_project(self, user_id, project_id):
        async with session_scope() as session:
            return serialize(await self.project(session, user_id, project_id))

    async def files(self, user_id, project_id, version_id=None):
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id)
            version = await session.scalar(select(WorkspaceVersion).where(WorkspaceVersion.project_id == project_id, WorkspaceVersion.id == (version_id or project.current_version_id)))
            if version is None:
                raise HTTPException(404, "Version not found")
            return [{"path": path, "content": content, "version_id": version.id} for path, content in version.files.items()]

    async def sources_valid(self, session, project_id, source_ids):
        if source_ids:
            found = set(await session.scalars(select(WorkspaceSource.id).where(WorkspaceSource.project_id == project_id, WorkspaceSource.id.in_(source_ids))))
            materials = set(await session.scalars(select(WorkspaceMaterial.id).where(WorkspaceMaterial.project_id == project_id, WorkspaceMaterial.id.in_(source_ids))))
            if set(source_ids) - found - materials:
                raise HTTPException(422, "Source reference does not belong to project")

    async def edit(self, user_id, project_id, payload):
        path = safe_path(payload.path, formal=True)
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            if project.current_version_id != payload.base_version_id:
                raise HTTPException(409, "Base version has changed")
            previous = await session.get(WorkspaceVersion, project.current_version_id)
            files = {**previous.files, path: payload.content}
            row = await self.new_version(session, project, files, "manual_edit", missing_facts=previous.missing_facts, source_ids=previous.source_ids, assets=previous.assets, main_file=previous.main_file)
            result = serialize(row)
        await self.sync_store(user_id, project_id)
        return result

    async def candidate(self, user_id, project_id, payload, run_id=None, tool_call_id=None):
        safe_path(payload.path, formal=True)
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            if run_id:
                auth = await self._require(session, user_id, project_id, run_id)
                if auth.scope.get("task_type") != "writing":
                    raise HTTPException(403, "Writing task required for candidate changes")
                if auth.scope.get("target_path") and auth.scope["target_path"] != payload.path:
                    raise HTTPException(403, "Candidate is outside authorized target")
                if auth.base_version_id != payload.base_version_id:
                    raise HTTPException(409, "Candidate base does not match task")
                allowed_sources = set(auth.scope.get("source_ids", [])) | set(auth.scope.get("attachment_ids", []))
                if set(payload.source_ids) - allowed_sources:
                    raise HTTPException(403, "Candidate references sources outside authorized task")
            base = await session.scalar(select(WorkspaceVersion).where(WorkspaceVersion.id == payload.base_version_id, WorkspaceVersion.project_id == project_id))
            if base is None:
                raise HTTPException(422, "Unknown base version")
            if run_id and auth.scope.get("target_range"):
                bounds = auth.scope["target_range"]
                before = auth.scope.get("draft_files", base.files).get(payload.path, "").splitlines(keepends=True)
                after = payload.content.splitlines(keepends=True)
                start, end = bounds["start_line"] - 1, bounds["end_line"]
                suffix_length = len(before) - end
                if len(after) < start + suffix_length or after[:start] != before[:start] or (suffix_length and after[-suffix_length:] != before[end:]):
                    raise HTTPException(403, "Candidate changes exceed authorized line range")
            await self.sources_valid(session, project_id, payload.source_ids)
            row = WorkspaceCandidate(id=new_id(), project_id=project_id, run_id=run_id, **payload.model_dump())
            session.add(row)
            await self.log(session, project, "candidate_created", candidate_id=row.id, run_id=run_id,
                version_id=row.base_version_id, path=row.path)
            await session.flush()
            if run_id and tool_call_id:
                from app.repositories.events import event_repository
                await event_repository.append(session, run_id, "workspace.candidate.created", {
                    "tool_call_id": tool_call_id, "tool_name": "workspace_write_candidate",
                    "action": "candidate", "status": "completed", "project_id": project_id,
                    "candidate_id": row.id, "resources": [{"id": row.id, "path": row.path, "kind": "file"}],
                }, event_key=f"candidate:{row.id}:saved", status="completed")
            return serialize(row)

    async def decide_candidate(self, user_id, project_id, candidate_id, accept):
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            row = await session.scalar(select(WorkspaceCandidate).where(WorkspaceCandidate.id == candidate_id, WorkspaceCandidate.project_id == project_id).with_for_update())
            if row is None:
                raise HTTPException(404, "Candidate not found")
            if row.status != "pending":
                raise HTTPException(409, "Candidate already decided")
            if accept:
                if project.current_version_id != row.base_version_id:
                    raise HTTPException(409, "Candidate base version has changed")
                base = await session.get(WorkspaceVersion, row.base_version_id)
                version = await self.new_version(session, project, {**base.files, row.path: row.content}, "candidate_accept",
                    missing_facts=list(dict.fromkeys([*base.missing_facts, *row.missing_facts])), source_ids=list(dict.fromkeys([*base.source_ids, *row.source_ids])), assets=base.assets, main_file=base.main_file)
                result = serialize(version)
                await self.log(session, project, "candidate_accepted", candidate_id=row.id,
                    run_id=row.run_id, version_id=version.id, path=row.path)
            else:
                result = {"id": row.id, "status": "rejected"}
                await self.log(session, project, "candidate_rejected", candidate_id=row.id, run_id=row.run_id,
                    version_id=row.base_version_id, path=row.path)
            row.status = "accepted" if accept else "rejected"
        if accept:
            await self.sync_store(user_id, project_id)
        return result

    async def list_records(self, user_id, project_id, model):
        async with session_scope() as session:
            await self.project(session, user_id, project_id)
            rows = await session.scalars(select(model).where(model.project_id == project_id).order_by(model.created_at.desc()))
            return [serialize(row) for row in rows]

    async def restore(self, user_id, project_id, version_id, base_version_id):
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            if project.current_version_id != base_version_id:
                raise HTTPException(409, "Base version has changed")
            old = await session.scalar(select(WorkspaceVersion).where(WorkspaceVersion.id == version_id, WorkspaceVersion.project_id == project_id))
            if old is None:
                raise HTTPException(404, "Version not found")
            row = await self.new_version(session, project, old.files.copy(), "restore", missing_facts=old.missing_facts, source_ids=old.source_ids, assets=old.assets, main_file=old.main_file)
            result = serialize(row)
        await self.sync_store(user_id, project_id)
        return result

    async def upload_material(self, user_id, project_id, upload):
        filename = upload.filename or ""
        safe_path(filename)
        if "/" in filename or Path(filename).suffix.lower() not in MATERIAL_EXTENSIONS:
            raise HTTPException(422, "Unsupported material type")
        limit = int(getattr(settings, "workspace_material_max_bytes", 50 * 1024 * 1024))
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            identifier = new_id()
            folder = checked_dir(project_dir(user_id, project_id) / "inputs")
            target = folder / (identifier + Path(filename).suffix.lower())
            size, digest = 0, hashlib.sha256()
            try:
                with target.open("xb") as handle:
                    while chunk := await upload.read(1024 * 1024):
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(413, "Material exceeds size limit")
                        digest.update(chunk)
                        handle.write(chunk)
                if size == 0:
                    raise HTTPException(422, "Empty material")
                row = WorkspaceMaterial(id=identifier, project_id=project_id, filename=filename, sha256=digest.hexdigest(), size_bytes=size)
                session.add(row)
                await self.log(session, project, "material_uploaded", material_id=identifier, sha256=row.sha256)
                await session.flush()
                return serialize(row)
            except BaseException:
                target.unlink(missing_ok=True)
                raise

    async def add_source(self, user_id, project_id, payload):
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id, lock=True)
            paper = await session.get(Paper, payload.paper_id)
            if paper is None:
                raise HTTPException(404, "Shared paper not found")
            if payload.page_start and payload.page_end and payload.page_start > payload.page_end:
                raise HTTPException(422, "Invalid page range")
            existing = await session.scalar(select(WorkspaceSource).where(WorkspaceSource.project_id == project_id, WorkspaceSource.paper_id == paper.paper_id))
            if existing:
                return serialize(existing)
            upload = await session.scalar(select(Upload).where(Upload.paper_id == paper.paper_id).order_by(Upload.created_at))
            material_name = None
            if upload:
                original = Path(upload.file_path).absolute()
                upload_root = Path(settings.upload_dir).resolve()
                if not original.resolve().is_relative_to(upload_root) or any(item.is_symlink() for item in (original, *original.parents)):
                    raise HTTPException(409, "Shared paper storage integrity failure")
                if original.is_file():
                    if original.stat().st_size > int(getattr(settings, "workspace_material_max_bytes", 50 * 1024 * 1024)):
                        raise HTTPException(413, "Shared paper exceeds material limit")
                    data = original.read_bytes()
                    if len(data) > int(getattr(settings, "workspace_material_max_bytes", 50 * 1024 * 1024)):
                        raise HTTPException(413, "Shared paper exceeds material limit")
                    digest = hashlib.sha256(data).hexdigest()
                    if paper.file_hash and digest != paper.file_hash:
                        raise HTTPException(409, "Shared paper hash mismatch")
                    material_name = "source-" + new_id() + ".pdf"
                    target = checked_dir(project_dir(user_id, project_id) / "inputs") / material_name
                    with target.open("xb") as handle:
                        handle.write(data)
            row = WorkspaceSource(id=new_id(), project_id=project_id, paper_id=paper.paper_id,
                metadata_json={"title": paper.title, "authors": paper.authors, "year": paper.year, "sha256": paper.file_hash,
                    "input_filename": material_name,
                    **payload.model_dump(exclude={"paper_id"})})
            session.add(row)
            await self.log(session, project, "source_added", source_id=row.id)
            await session.flush()
            return serialize(row)

    async def create_task_authorization(self, user_id, project_id, run_id, task_type, target_path=None, attachment_ids=None, target_range=None, skill_versions=None, shared_write_authorized=False, *, session=None):
        if task_type not in {"analysis", "writing", "compile"}:
            raise HTTPException(422, "Unsupported workspace task")
        if target_path:
            safe_path(target_path, formal=True)
        if target_range and (not target_path or set(target_range) != {"start_line", "end_line"} or
            target_range["start_line"] < 1 or target_range["end_line"] < target_range["start_line"]):
            raise HTTPException(422, "Target range requires valid start_line/end_line and target_path")
        async def create(session):
            project = await self.project(session, user_id, project_id, lock=True)
            run = await session.get(Run, run_id)
            if run is None or run.user_id != user_id or run.input_json.get("project_id") != project_id:
                raise HTTPException(403, "Run does not belong to workspace")
            await self.sources_valid(session, project_id, attachment_ids or [])
            from app.workspaces.drafts import draft_service
            if run.input_json.get("draft_revision") is not None:
                from app.models.workspace import WorkspaceDraftRevision
                draft = await session.scalar(select(WorkspaceDraftRevision).where(
                    WorkspaceDraftRevision.project_id == project_id,
                    WorkspaceDraftRevision.revision == run.input_json["draft_revision"]))
                if draft is None:
                    raise HTTPException(409, "Pinned draft revision is unavailable")
                if run.input_json.get("draft_base_version_id", draft.base_version_id) != draft.base_version_id:
                    raise HTTPException(409, "Pinned draft base version does not match")
            else:
                # Legacy or dynamically prepared workspace Runs acquire their
                # one immutable snapshot when the authorization is prepared.
                _, draft = await draft_service._current(session, project)
                run.input_json = {**run.input_json, "draft_revision": draft.revision,
                    "draft_base_version_id": draft.base_version_id}
            scope = {"draft_revision": draft.revision, "draft_revision_id": draft.id,
                "draft_files": draft.files, "draft_assets": draft.assets, "main_file": target_path if task_type == "compile" and target_path else draft.main_file,
                "task_type": task_type, "target_path": target_path, "attachment_ids": attachment_ids or [], "target_range": target_range,
                "skill_versions": run.input_json.get("workspace_skill_versions", skill_versions or []), "base_version_id": draft.base_version_id}
            if settings.sandbox_user_enabled:
                from app.workspaces.instructions import project_instructions
                scope["instruction_version"] = project_instructions.preview(user_id, project_id)["published"]
                scope["shared_write_authorized"] = bool(shared_write_authorized)
            existing = await session.get(WorkspaceTaskAuthorization, run_id)
            if existing:
                comparison_keys = ("task_type", "target_path", "attachment_ids", "target_range")
                if settings.sandbox_user_enabled:
                    comparison_keys += ("shared_write_authorized",)
                if existing.user_id != user_id or existing.project_id != project_id or any(existing.scope.get(key) != scope.get(key) for key in comparison_keys):
                    raise HTTPException(409, "Run scope is immutable")
                return serialize(existing)
            if target_range:
                version = await session.get(WorkspaceVersion, project.current_version_id)
                if target_range["end_line"] > len(draft.files.get(target_path, "").splitlines()):
                    raise HTTPException(422, "Target range exceeds existing file")
            scope["source_ids"] = [] if task_type == 'compile' else list(await session.scalars(
                select(WorkspaceSource.id).where(WorkspaceSource.project_id == project_id)))
            inputs = checked_dir(project_dir(user_id, project_id) / "inputs")
            task_inputs = checked_dir(project_dir(user_id, project_id) / "tasks" / run_id / "inputs")
            scope["input_manifest"] = []
            selected_materials = list(await session.scalars(select(WorkspaceMaterial).where(WorkspaceMaterial.project_id == project_id, WorkspaceMaterial.id.in_(attachment_ids or []))))
            selected_sources = list(await session.scalars(select(WorkspaceSource).where(WorkspaceSource.project_id == project_id, WorkspaceSource.id.in_(scope["source_ids"]))))
            frozen = [(item.id + Path(item.filename).suffix.lower(), item.sha256, item.id) for item in selected_materials]
            frozen += [(item.metadata_json["input_filename"], item.metadata_json["sha256"], item.id) for item in selected_sources if item.metadata_json.get("input_filename")]
            for filename, expected_hash, source_id in frozen:
                original = inputs / safe_path(filename)
                if original.is_symlink() or not original.is_file():
                    raise HTTPException(409, "Input material unavailable")
                data = original.read_bytes()
                if hashlib.sha256(data).hexdigest() != expected_hash:
                    raise HTTPException(409, "Input material hash mismatch")
                destination = task_inputs / filename
                if destination.is_symlink():
                    raise HTTPException(409, "Symlink in task input")
                if destination.exists():
                    if destination.read_bytes() != data:
                        raise HTTPException(409, "Task input snapshot conflict")
                else:
                    with destination.open("xb") as handle:
                        handle.write(data)
                scope["input_manifest"].append({"filename": filename, "sha256": expected_hash, "source_id": source_id})
            row = WorkspaceTaskAuthorization(run_id=run_id, user_id=user_id, project_id=project_id,
                base_version_id=draft.base_version_id, scope=scope, expires_at=utcnow() + timedelta(hours=24))
            session.add(row)
            await self.log(session, project, "task_authorization_created", run_id=run_id, scope=scope)
            await session.flush()
            return serialize(row)

        if session is not None:
            return await create(session)
        async with session_scope() as owned_session:
            return await create(owned_session)

    async def get_task_authorization(self, user_id, run_id):
        async with session_scope() as session:
            row = await session.get(WorkspaceTaskAuthorization, run_id)
            if row is None:
                return None
            if row.user_id != user_id:
                raise HTTPException(404, "Task authorization not found")
            await self.project(session, user_id, row.project_id)
            return serialize(row)

    async def approve_task(self, user_id, run_id, approved, *, session=None):
        async def decide(session):
            await transaction_lock(session, user_id)
            row = await session.get(WorkspaceTaskAuthorization, run_id)
            if row is None or row.user_id != user_id:
                raise HTTPException(404, "Task authorization not found")
            project = await self.project(session, user_id, row.project_id, lock=True)
            if row.expires_at <= utcnow():
                raise HTTPException(409, "Task authorization expired")
            if row.status != "pending":
                raise HTTPException(409, "Task already decided")
            row.status = "approved" if approved else "rejected"
            await self.log(session, project, "task_authorization_decided", run_id=run_id, approved=bool(approved))
            return serialize(row)
        if session is not None:
            return await decide(session)
        async with session_scope() as owned_session:
            return await decide(owned_session)

    async def _require(self, session, user_id, project_id, run_id):
        await self.project(session, user_id, project_id)
        row = await session.get(WorkspaceTaskAuthorization, run_id)
        run = await session.get(Run, run_id)
        if row is None or row.user_id != user_id or row.project_id != project_id or row.status != "approved" or row.expires_at <= utcnow():
            raise HTTPException(403, "Approved workspace task required")
        if run is None or run.user_id != user_id or run.input_json.get("project_id") != project_id or run.status != "running":
            raise HTTPException(403, "Run is not active in workspace")
        return row

    async def require_authorization(self, user_id, project_id, run_id):
        async with session_scope() as session:
            return serialize(await self._require(session, user_id, project_id, run_id))

    async def validate_run(self, user_id, project_id):
        return await self.get_project(user_id, project_id)

    async def snapshot(self, user_id, project_id, run_id=None, *, draft_revision=None):
        if self.store is None or self.store_backend != "postgres":
            raise HTTPException(503, "Persistent workspace Store unavailable")
        async with session_scope() as session:
            project = await self.project(session, user_id, project_id)
            saved = await self.store.aget(("workspaces", user_id), project_id)
            if saved is None or saved.value.get("user_id") != user_id or saved.value.get("version_id") != project.current_version_id:
                raise HTTPException(409, "Workspace Store requires reconciliation")
            version_id = project.current_version_id
            if run_id:
                auth = await self._require(session, user_id, project_id, run_id)
                version_id = auth.base_version_id
            base = project_dir(user_id, project_id)
            from app.workspaces.drafts import draft_service
            scope = auth.scope if run_id else {}
            if not run_id and draft_revision is not None:
                from app.models.workspace import WorkspaceDraftRevision
                draft = await session.scalar(select(WorkspaceDraftRevision).where(
                    WorkspaceDraftRevision.project_id == project_id,
                    WorkspaceDraftRevision.revision == draft_revision))
                if draft is None:
                    raise HTTPException(404, "Pinned draft revision not found")
                scope = {"draft_revision": draft.revision, "draft_files": draft.files,
                    "draft_assets": draft.assets or {}}
                version_id = draft.base_version_id
            uses_draft = "draft_revision" in scope
            if uses_draft:
                formal = checked_dir(base / "tasks" / run_id / "draft") if run_id else checked_dir(
                    base / "snapshots" / "draft" / str(scope["draft_revision"]))
                files, assets = scope["draft_files"], scope.get("draft_assets", {})
            else:
                version = await session.get(WorkspaceVersion, version_id)
                if version is None or version.project_id != project_id:
                    raise HTTPException(409, "Formal version metadata missing")
                # The database is authoritative. The historical versions/ disk
                # cache is neither inspected nor mounted, so its loss or drift
                # cannot block preparation. This generated view is disposable.
                formal = checked_dir(base / "snapshots" / "formal" / version_id)
                files, assets = version.files, version.assets or {}
            frozen = {path: content.encode("utf-8") for path, content in files.items()}
            for path, entry in assets.items():
                frozen[path] = draft_service._asset_data(user_id, project_id, entry["sha256"], entry["size_bytes"])
            for filename, data in frozen.items():
                path = formal / safe_path(filename)
                checked_dir(path.parent)
                if path.is_symlink():
                    raise HTTPException(409, "Symlink in workspace snapshot")
                if path.exists() and path.read_bytes() == data:
                    continue
                if uses_draft and path.exists():
                    raise HTTPException(409, "Draft snapshot integrity failure")
                # Rebuild a missing/stale generated formal view atomically;
                # never modify the historical version or replay a command.
                temporary = path.with_name(".snapshot-" + new_id())
                try:
                    with temporary.open("xb") as handle:
                        handle.write(data)
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            actual_files = set()
            for path in formal.rglob("*"):
                if path.is_symlink():
                    raise HTTPException(409, "Symlink in workspace snapshot")
                if path.is_file():
                    actual_files.add(path.relative_to(formal).as_posix())
            if uses_draft and actual_files != set(frozen):
                raise HTTPException(409, "Draft snapshot has unexpected files")
            source_query = select(WorkspaceSource).where(WorkspaceSource.project_id == project_id)
            if run_id:
                source_query = source_query.where(WorkspaceSource.id.in_(auth.scope.get("source_ids", [])))
            elif draft_revision is not None:
                source_query = source_query.where(WorkspaceSource.id.in_([]))
            sources = list(await session.scalars(source_query))
            inputs = checked_dir(base / "inputs")
            material_query = select(WorkspaceMaterial).where(WorkspaceMaterial.project_id == project_id)
            if run_id or draft_revision is not None:
                material_query = material_query.where(WorkspaceMaterial.id.in_([]))
            materials = await session.scalars(material_query)
            for material in materials:
                path = inputs / (material.id + Path(material.filename).suffix.lower())
                if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != material.sha256:
                    raise HTTPException(409, "Material integrity failure")
            for source in ([] if run_id or draft_revision is not None else sources):
                filename = source.metadata_json.get("input_filename")
                if filename:
                    path = inputs / safe_path(filename)
                    if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != source.metadata_json["sha256"]:
                        raise HTTPException(409, "Shared source integrity failure")
            if run_id:
                inputs = checked_dir(base / "tasks" / run_id / "inputs", create=False)
                for item in auth.scope.get("input_manifest", []):
                    path = inputs / safe_path(item["filename"])
                    if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                        raise HTTPException(409, "Task input snapshot integrity failure")
                allowed = {item["filename"] for item in auth.scope.get("input_manifest", [])}
                if not inputs.is_dir() or {item.name for item in inputs.iterdir()} != allowed:
                    raise HTTPException(409, "Task input snapshot has unexpected files")
            candidate_dir = checked_dir(base / "tasks" / (run_id or "preview") / "candidates")
            # A backend running as root still provisions candidate mounts for the
            # fixed unprivileged execution user. No recursive chmod/chown occurs.
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(candidate_dir, 1000, 1000)
                os.chmod(candidate_dir, 0o700)
            return {"project_id": project_id, "user_id": user_id, "version_id": version_id,
                "template_version": project.template_version, "inputs_dir": str(inputs),
                "formal_dir": str(formal), "candidate_dir": str(candidate_dir),
                **({"instruction_version": auth.scope.get("instruction_version")} if run_id and settings.sandbox_user_enabled else {}),
                "sources": [serialize(row) for row in sources]}

workspace_service = WorkspaceService()
