"""User skill imports and journalled activation of immutable project releases.

All activation steps are rechecked on recovery; a pending journal blocks new tasks.
The sandbox mounts the checked release directories read-only at task start.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import zipfile
import yaml
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.agent.resources import agent_resources
from app.config import settings
from app.db import session_scope
from app.models.workspace_skills import ProjectSkillBinding, SkillSyncOperation, WorkspaceSkill

PREINSTALLED = frozenset({"python", "numpy", "pandas", "scipy", "matplotlib", "seaborn", "openpyxl", "pymupdf", "python-docx", "xelatex", "latexmk", "bibtex", "biber"})
ALLOWED_SUFFIXES = frozenset({".md", ".txt", ".json", ".yaml", ".yml", ".py", ".tex", ".bib", ".cls", ".sty", ".csv"})
BUILTIN_ROOT = Path(__file__).parent / "builtin"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _user_root(user_id: str) -> Path:
    return Path(settings.sandbox_storage_root).resolve() / "skills" / _digest(user_id.encode())


def _child(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if not relative or "\\" in relative or path.is_absolute() or any(p in {".", "..", ""} for p in relative.split("/")) or ":" in relative or "\x00" in relative:
        raise ValueError("Invalid skill file path")
    target = root.joinpath(*path.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Skill path escapes its release directory")
    for ancestor in (root, *target.parents, target):
        if ancestor.is_symlink():
            raise ValueError("Symbolic links are not allowed in skill storage")
    return target


def inspect_skill_zip(data: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    if len(data) > settings.workspace_skill_max_zip_bytes:
        raise ValueError("Skill archive exceeds the upload limit")
    files: dict[str, bytes] = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > settings.workspace_skill_max_files:
            raise ValueError("Too many skill files")
        for entry in entries:
            # ZipInfo can normalize separators or truncate NULs; validate the
            # original member name before trusting its normalized filename.
            _child(Path("skill-check"), entry.orig_filename.rstrip("/"))
            name = entry.filename.rstrip("/")
            _child(Path("skill-check"), name)
            mode = entry.external_attr >> 16
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Links and special files are not supported")
            if entry.is_dir():
                continue
            if name.casefold() in {key.casefold() for key in files}:
                raise ValueError("Duplicate archive path")
            if PurePosixPath(name).suffix.lower() not in ALLOWED_SUFFIXES or entry.flag_bits & 1:
                raise ValueError("Unsupported or encrypted skill file")
            total += entry.file_size
            if total > settings.workspace_skill_max_unpacked_bytes:
                raise ValueError("Skill archive exceeds the unpacked limit")
            with archive.open(entry) as handle:
                content = handle.read(settings.workspace_skill_max_unpacked_bytes + 1)
            if len(content) != entry.file_size:
                raise ValueError("Archive size mismatch")
            files[name] = content
    if "SKILL.md" not in files:
        raise ValueError("A root SKILL.md is required")
    markdown = files["SKILL.md"].decode("utf-8")
    match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|$)", markdown, re.DOTALL)
    if not match:
        raise ValueError("SKILL.md requires name and description frontmatter")
    try:
        fields = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise ValueError("Invalid SKILL.md YAML frontmatter") from exc
    if not isinstance(fields, dict):
        raise ValueError("SKILL.md frontmatter must be an object")
    name = fields.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) or not isinstance(fields.get("description"), str) or not fields["description"].strip():
        raise ValueError("Invalid skill name or missing description")
    environment: dict[str, Any] = {}
    if "manifest.json" in files:
        environment = json.loads(files["manifest.json"])
        if not isinstance(environment, dict):
            raise ValueError("manifest.json must be an object")
    requirements = environment.get("requires", [])
    if not isinstance(requirements, list) or not all(isinstance(item, str) for item in requirements):
        raise ValueError("Skill requires must be a list of preinstalled dependency names")
    missing = sorted(set(item.lower() for item in requirements) - PREINSTALLED)
    if missing:
        raise ValueError(f"Dependencies are not preinstalled: {', '.join(missing)}")
    entrypoint = environment.get("entry", "SKILL.md")
    if entrypoint not in files:
        raise ValueError("Skill entry does not exist")
    listing = [{"path": path, "sha256": _digest(body), "size_bytes": len(body)} for path, body in sorted(files.items())]
    release_hash = _digest(json.dumps(listing, sort_keys=True).encode())
    version = str(environment.get("version") or fields.get("version") or release_hash[:16])
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", version):
        raise ValueError("Invalid skill version")
    return {"namespace": "user", "name": name, "version": version, "sha256": release_hash, "files": listing, "entry": entrypoint, "requires": requirements}, files


def _verify(root: Path, manifest: dict[str, Any]) -> None:
    expected = {item["path"] for item in manifest["files"]}
    actual = {str(path.relative_to(root).as_posix()) for path in root.rglob("*") if path.is_file()}
    if actual != expected or any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("Skill release file set changed")
    for item in manifest["files"]:
        path = _child(root, item["path"])
        if _digest(path.read_bytes()) != item["sha256"]:
            raise ValueError("Skill release hash mismatch")


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Invalid skill marker")
    temporary = path.with_name(f".{uuid4()}.tmp")
    with temporary.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _public(skill: WorkspaceSkill) -> dict[str, Any]:
    return {"id": skill.id, "name": skill.name, "version": skill.version, "status": skill.status, "manifest": skill.manifest, "created_at": skill.created_at}


class WorkspaceSkillService:
    @staticmethod
    def _store():
        if agent_resources.backend != "postgres" or agent_resources.store is None:
            raise RuntimeError("Persistent skill Store is unavailable")
        return agent_resources.store

    async def _get(self, session, user_id: str, skill_id: str) -> WorkspaceSkill:
        value = await session.get(WorkspaceSkill, skill_id)
        if value is None or value.user_id != user_id:
            raise LookupError("Skill not found")
        return value

    async def upload(self, user_id: str, data: bytes) -> dict[str, Any]:
        from app.workspaces.service import user_execution_lock
        manifest, files = inspect_skill_zip(data)
        async with user_execution_lock(user_id):
            async with session_scope() as session:
                existing = (await session.execute(select(WorkspaceSkill).where(WorkspaceSkill.user_id == user_id, WorkspaceSkill.name == manifest["name"], WorkspaceSkill.version == manifest["version"]))).scalar_one_or_none()
                if existing:
                    if existing.manifest["sha256"] != manifest["sha256"]:
                        raise ValueError("A different immutable release already uses this version")
                    _verify(_user_root(user_id) / "releases" / existing.id, existing.manifest)
                    return _public(existing)
                skill = WorkspaceSkill(user_id=user_id, name=manifest["name"], version=manifest["version"], status="draft", manifest=manifest)
                session.add(skill)
                await session.flush()
                root = _user_root(user_id)
                staging = root / "staging" / skill.id
                staging.mkdir(parents=True, exist_ok=False)
                for name, body in files.items():
                    path = _child(staging, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(body)
                _verify(staging, manifest)
                destination = root / "releases" / skill.id
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staging, destination)
                return _public(skill)

    async def list(self, user_id: str) -> list[dict[str, Any]]:
        async with session_scope() as session:
            values = (await session.execute(select(WorkspaceSkill).where(WorkspaceSkill.user_id == user_id).order_by(WorkspaceSkill.created_at.desc()))).scalars().all()
            return [_public(value) for value in values]

    async def activate(self, user_id: str, skill_id: str) -> dict[str, Any]:
        from app.workspaces.service import user_execution_lock
        async with user_execution_lock(user_id):
            async with session_scope() as session:
                skill = await self._get(session, user_id, skill_id)
                _verify(_user_root(user_id) / "releases" / skill.id, skill.manifest)
                skill.status = "active"
                return _public(skill)

    async def enable(self, user_id: str, project_id: str, skill_id: str) -> dict[str, Any]:
        from app.workspaces.service import user_execution_lock, workspace_service
        self._store()
        async with user_execution_lock(user_id):
            await workspace_service.snapshot(user_id, project_id)
            await self.recover(user_id, project_id)
            async with session_scope() as session:
                skill = await self._get(session, user_id, skill_id)
                if skill.status != "active":
                    raise ValueError("Review and activate the draft before enabling it")
                binding = (await session.execute(select(ProjectSkillBinding).where(ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id, ProjectSkillBinding.name == skill.name).with_for_update())).scalar_one_or_none()
                if binding is None:
                    binding = ProjectSkillBinding(project_id=project_id, user_id=user_id, name=skill.name, history=[])
                    session.add(binding)
                    await session.flush()
                operation = SkillSyncOperation(user_id=user_id, project_id=project_id, name=skill.name, skill_id=skill.id, previous_skill_id=binding.skill_id, status="prepared")
                session.add(operation)
                await session.flush()
                binding.pending_operation_id = operation.id
                operation_id = operation.id
            return await self._commit(operation_id)

    async def _commit(self, operation_id: str) -> dict[str, Any]:
        store = self._store()
        async with session_scope() as session:
            operation = await session.get(SkillSyncOperation, operation_id)
            if operation is None:
                raise LookupError("Skill operation not found")
            skill = await self._get(session, operation.user_id, operation.skill_id)
            manifest = skill.manifest
            user_id, project_id, name, skill_id = operation.user_id, operation.project_id, operation.name, skill.id
            previous = operation.previous_skill_id
        root = _user_root(user_id)
        marker_path = root / "projects" / project_id / f"{name}.json"
        try:
            _verify(root / "releases" / skill_id, manifest)
            # Durable, atomically replaced pointer; the manifest covers every file.
            _atomic_json(marker_path, {"operation_id": operation_id, "skill_id": skill_id, "sha256": manifest["sha256"]})
            async with session_scope() as session:
                operation = await session.get(SkillSyncOperation, operation_id)
                operation.status = "files_committed"
            await store.aput((user_id, "workspace", project_id, "skills"), name, {"operation_id": operation_id, "skill_id": skill_id, "sha256": manifest["sha256"]})
            async with session_scope() as session:
                operation = await session.get(SkillSyncOperation, operation_id)
                binding = (await session.execute(select(ProjectSkillBinding).where(ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id, ProjectSkillBinding.name == name).with_for_update())).scalar_one()
                if binding.pending_operation_id != operation_id:
                    raise RuntimeError("Skill activation journal changed")
                binding.skill_id = skill_id
                binding.history = [*binding.history, skill_id]
                binding.pending_operation_id = None
                operation.status = "completed"
                operation.error = None
            return {"status": "completed", "operation_id": operation_id, "skill_id": skill_id}
        except Exception as exc:
            # Rollback itself is journalled. Failure leaves a pending operation and
            # prevents new dependent tasks; it never silently selects an old release.
            try:
                previous_hash = None
                if previous:
                    async with session_scope() as session:
                        old = await self._get(session, user_id, previous)
                        _verify(root / "releases" / previous, old.manifest)
                        previous_hash = old.manifest["sha256"]
                reverted = {"skill_id": previous, "sha256": previous_hash, "operation_id": operation_id}
                _atomic_json(marker_path, reverted)
                await store.aput((user_id, "workspace", project_id, "skills"), name, reverted)
                async with session_scope() as session:
                    operation = await session.get(SkillSyncOperation, operation_id)
                    operation.status = "rolled_back"
                    operation.error = str(exc)
                    binding = (await session.execute(select(ProjectSkillBinding).where(ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id, ProjectSkillBinding.name == name))).scalar_one()
                    binding.pending_operation_id = None
            except Exception:
                async with session_scope() as session:
                    operation = await session.get(SkillSyncOperation, operation_id)
                    operation.status = "recovery_required"
                    operation.error = "Skill activation needs reconciliation"
            raise RuntimeError("Skill activation failed; the previous verified release is preserved when rollback succeeds") from exc

    async def recover(self, user_id: str, project_id: str) -> None:
        async with session_scope() as session:
            pending = (await session.execute(select(SkillSyncOperation).where(SkillSyncOperation.user_id == user_id, SkillSyncOperation.project_id == project_id, SkillSyncOperation.status.not_in(["completed", "rolled_back"])))).scalars().all()
            identifiers = [item.id for item in pending]
        for identifier in identifiers:
            await self._commit(identifier)

    async def bindings(self, user_id: str, project_id: str) -> list[dict[str, Any]]:
        from app.workspaces.service import workspace_service
        # Listing skill metadata must not prepare a sandbox or validate unrelated
        # project materials before a task has selected its actual input scope.
        await workspace_service.validate_run(user_id, project_id)
        async with session_scope() as session:
            result = (await session.execute(select(ProjectSkillBinding).where(ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id))).scalars().all()
            return [{"name": value.name, "skill_id": value.skill_id, "history": value.history, "pending_operation_id": value.pending_operation_id} for value in result]

    async def rollback(self, user_id: str, project_id: str, skill_id: str) -> dict[str, Any]:
        async with session_scope() as session:
            skill = await self._get(session, user_id, skill_id)
            binding = (await session.execute(select(ProjectSkillBinding).where(ProjectSkillBinding.project_id == project_id, ProjectSkillBinding.user_id == user_id, ProjectSkillBinding.name == skill.name))).scalar_one_or_none()
            if binding is None or skill_id not in binding.history:
                raise ValueError("Only a previously enabled release can be restored")
        return await self.enable(user_id, project_id, skill_id)

    async def pin_project_versions(self, user_id: str, project_id: str) -> list[dict[str, Any]]:
        from app.workspaces.service import user_execution_lock
        async with user_execution_lock(user_id):
            await self.recover(user_id, project_id)
            store = self._store()
            bindings = await self.bindings(user_id, project_id)
            pinned: list[dict[str, Any]] = []
            for binding in bindings:
                if binding["pending_operation_id"]:
                    raise RuntimeError("Skill synchronization is incomplete")
                if not binding["skill_id"]:
                    continue
                async with session_scope() as session:
                    skill = await self._get(session, user_id, binding["skill_id"])
                    manifest = skill.manifest
                directory = _user_root(user_id) / "releases" / binding["skill_id"]
                _verify(directory, manifest)
                marker = json.loads((_user_root(user_id) / "projects" / project_id / f'{binding["name"]}.json').read_text())
                recorded = await store.aget((user_id, "workspace", project_id, "skills"), binding["name"])
                if recorded is None or recorded.value != marker or marker["skill_id"] != binding["skill_id"] or marker["sha256"] != manifest["sha256"]:
                    raise RuntimeError("Skill Store and persistent files disagree")
                pinned.append({"namespace": "user", "name": binding["name"], "skill_id": binding["skill_id"], "sha256": manifest["sha256"], "directory": str(directory), "manifest": manifest})
            for directory in sorted(BUILTIN_ROOT.iterdir()):
                if directory.is_dir():
                    files = [{"path": p.relative_to(directory).as_posix(), "sha256": _digest(p.read_bytes()), "size_bytes": p.stat().st_size} for p in sorted(directory.rglob("*")) if p.is_file()]
                    release_hash = _digest(json.dumps(files, sort_keys=True).encode())
                    pinned.append({"namespace": "builtin", "name": directory.name, "skill_id": f"builtin:{directory.name}:{release_hash}", "sha256": release_hash, "directory": str(directory), "manifest": {"files": files, "entry": "SKILL.md", "requires": []}})
            # Persist builtin releases before creating a pending authorization.
            return await self.resolve_pinned(user_id, pinned)

    async def resolve_pinned(self, user_id: str, pins: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Resolve only task-pinned releases, never a later project activation."""
        resolved = []
        for pin in pins:
            if pin["namespace"] == "builtin":
                name = pin["name"]
                if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
                    raise ValueError("Invalid builtin skill")
                directory = BUILTIN_ROOT / name
                manifest = pin["manifest"]
            else:
                async with session_scope() as session:
                    skill = await self._get(session, user_id, pin["skill_id"])
                    manifest = skill.manifest
                if manifest["sha256"] != pin["sha256"]:
                    raise RuntimeError("Pinned skill changed")
                directory = _user_root(user_id) / "releases" / pin["skill_id"]
            if pin["namespace"] == "builtin":
                # Persist immutable copies: the sandbox never mounts backend code.
                release = Path(settings.sandbox_storage_root).resolve() / "skills" / "builtin" / pin["sha256"]
                if not release.exists():
                    _verify(directory, manifest)
                    staging = release.with_name(f".{uuid4()}.staging")
                    staging.mkdir(parents=True, exist_ok=False)
                    for item in manifest["files"]:
                        target = _child(staging, item["path"])
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(_child(directory, item["path"]).read_bytes())
                    _verify(staging, manifest)
                    try:
                        os.rename(staging, release)
                    except FileExistsError:
                        import shutil
                        shutil.rmtree(staging)
                _verify(release, manifest)
                directory = release
            else:
                _verify(directory, manifest)
            resolved.append({**pin, "directory": str(directory), "manifest": manifest})
        return resolved


workspace_skill_service = WorkspaceSkillService()
