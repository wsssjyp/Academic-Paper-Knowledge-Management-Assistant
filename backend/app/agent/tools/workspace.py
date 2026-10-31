"""Governed workspace capabilities; authentication IDs never come from model args."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec


class ReadArgs(BaseModel):
    path: str = Field(min_length=1, max_length=300)


class CandidateArgs(ReadArgs):
    content: str = Field(max_length=2_000_000)
    missing_facts: list[str] = Field(default_factory=list, max_length=200)
    source_ids: list[str] = Field(default_factory=list, max_length=200)


class EmptyArgs(BaseModel):
    pass


class CommandArgs(BaseModel):
    command: str = Field(min_length=1, max_length=32_000)
    timeout_seconds: int = Field(default=60, ge=1, le=60)


class UploadArgs(ReadArgs):
    content: str = Field(max_length=2_000_000)


class ExportArgs(ReadArgs):
    name: str = Field(default="", max_length=200)


class CompileArgs(BaseModel):
    main_path: str | None = Field(default=None, min_length=1, max_length=300,
        description="Omit to compile the task's authorized entry file; an explicit path must match that authorization.")
    candidate_id: str | None = Field(default=None, max_length=36)


async def _authorized(context: ToolContext):
    if context.read_only_scope or not context.project_id or not context.task_authorized:
        raise PermissionError("Root workspace task authorization is required")
    from app.workspaces.service import workspace_service
    return await workspace_service.require_authorization(context.user_id, context.project_id, context.run_id)


async def _read(args, context):
    await _authorized(context)
    from app.workspaces.tools import read_file
    return await read_file(user_id=context.user_id, project_id=context.project_id, run_id=context.run_id, path=args.path)


async def _sources(args, context):
    await _authorized(context)
    from app.workspaces.tools import get_sources
    sources = await get_sources(user_id=context.user_id, project_id=context.project_id, run_id=context.run_id)
    evidence = []
    for item in sources.get("papers", []):
        evidence.append({"id": f'workspace-source:{item["id"]}', "source_id": item["id"],
            "paper_id": item["paper_id"], "provenance": item.get("metadata_json", {})})
    for item in sources.get("materials", []):
        evidence.append({"id": f'workspace-material:{item["id"]}', "source_id": item["id"],
            "filename": item["filename"], "sha256": item["sha256"]})
    return {**sources, "evidence": evidence}


async def _candidate(args, context):
    await _authorized(context)
    from app.workspaces.tools import write_candidate
    candidate = await write_candidate(user_id=context.user_id, project_id=context.project_id, run_id=context.run_id,
        tool_call_id=context.tool_call_id, **args.model_dump())
    from app.agent.sandbox import sandbox_manager
    responses = await sandbox_manager.proxy(context).aupload_files([(f"/workspace/candidate/{args.path}", args.content.encode())])
    if responses[0].error:
        return {"candidate_version": candidate, "error": "Candidate saved, but sandbox synchronization failed"}
    return {"candidate_version": candidate}


async def _command(args, context):
    await _authorized(context)
    from app.agent.sandbox import sandbox_manager
    result = await sandbox_manager.proxy(context).aexecute(args.command, timeout=args.timeout_seconds)
    return {"output": result.output, "exit_code": result.exit_code, "truncated": result.truncated}


async def _upload(args, context):
    await _authorized(context)
    from app.workspaces.service import safe_path
    from app.agent.sandbox import sandbox_manager
    relative = safe_path(args.path)
    responses = await sandbox_manager.proxy(context).aupload_files([(f"/workspace/candidate/{relative}", args.content.encode())])
    return {"path": relative, "error": responses[0].error}


async def _artifact(context: ToolContext, name: str, data: bytes, mime: str, *, kind="workspace", missing_facts=None, version_id=None, persistent=False):
    from app.db import session_scope
    from app.repositories.artifacts import artifact_repository
    from app.models.orm import utcnow
    directory = settings.artifact_path / "workspace" / str(uuid4())
    directory.mkdir(parents=True, exist_ok=False)
    target = directory / Path(name).name
    target.write_bytes(data)
    async with session_scope() as session:
        artifact = await artifact_repository.create(session, thread_id=context.thread_id, run_id=context.run_id,
            user_id=context.user_id, path=str(target), kind=kind, mime_type=mime, size_bytes=len(data),
            expires_at=None if persistent else utcnow() + timedelta(seconds=settings.artifact_ttl_seconds))
        return {"artifact_id": artifact.id, "name": target.name, "media_type": mime,
            "size_bytes": len(data), "missing_facts": missing_facts or [], "version_id": version_id}


async def _export(args, context):
    await _authorized(context)
    from app.agent.sandbox import sandbox_manager
    from app.workspaces.service import safe_path
    path = safe_path(args.path)
    downloaded = (await sandbox_manager.proxy(context).adownload_files([f"/workspace/candidate/{path}"]))[0]
    if downloaded.error or downloaded.content is None:
        raise RuntimeError("Could not read the authorized task artifact")
    suffix = Path(path).suffix.lower()
    allowed = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".csv": "text/csv", ".json": "application/json", ".txt": "text/plain", ".tex": "application/x-tex", ".zip": "application/zip"}
    if suffix not in allowed:
        raise ValueError("Unsupported workspace artifact type")
    name = args.name or Path(path).name
    if Path(name).suffix.lower() != suffix or name != Path(name).name or "\\" in name:
        raise ValueError("Artifact name must preserve its file type")
    artifact = await _artifact(context, name, downloaded.content, allowed[suffix])
    return {"artifacts": [artifact]}


async def _compile(args, context):
    auth = await _authorized(context)
    if auth.get("scope", {}).get("task_type") != "compile" and not auth.get("scope", {}).get("compile_requested"):
        raise PermissionError("Compilation requires an explicit user request bound to the authorized scope")
    scope = auth.get("scope", {})
    main_path = args.main_path or scope.get("target_path") or scope.get("main_file")
    if not main_path:
        raise ValueError("Authorized compilation entry file is missing")
    if scope.get("target_path") and main_path != scope["target_path"]:
        raise PermissionError("Compilation entry differs from the authorized target; start a new task to change scope")
    from app.workspaces.compilation import compile_snapshot
    from app.workspaces.service import workspace_service
    from app.models.workspace import WorkspaceCandidate, WorkspaceVersion
    from app.db import session_scope
    from app.agent.resources import agent_resources
    namespace = (context.user_id, "workspace", context.project_id, "compile_attempts")
    previous = await agent_resources.store.aget(namespace, context.run_id)
    attempts = int(previous.value.get("count", 0)) if previous else 0
    if attempts >= 3:
        raise RuntimeError("Compilation allows the initial attempt and at most two repairs")
    await agent_resources.store.aput(namespace, context.run_id, {"count": attempts + 1})
    revision = scope.get("draft_revision")
    assets = scope.get("draft_assets", {})
    base_version_id = auth["base_version_id"]
    files = dict(scope.get("draft_files") or {})
    if not files:
        files = {item["path"]: item["content"] for item in await workspace_service.files(context.user_id, context.project_id, base_version_id)}
    async with session_scope() as session:
        version = await session.get(WorkspaceVersion, base_version_id)
        missing = list(version.missing_facts)
        if revision is None:
            assets = getattr(version, "assets", {}) or {}
        if args.candidate_id:
            candidate = await session.get(WorkspaceCandidate, args.candidate_id)
            if candidate is None or candidate.project_id != context.project_id or candidate.base_version_id != base_version_id or candidate.run_id != context.run_id:
                raise ValueError("Candidate is outside the authorized task snapshot")
            files[candidate.path] = candidate.content
            missing.extend(candidate.missing_facts)
    return await compile_snapshot(context, files=files, assets=assets,
        main_file=main_path, version_id=base_version_id, draft_revision=revision,
        candidate_id=args.candidate_id, missing_facts=missing)


def register_workspace_tools(registry: ToolRegistry) -> None:
    specs = [
        ("workspace_read_file", "Read a file from the task's pinned formal version.", ReadArgs, _read, True, 30),
        ("workspace_sources", "List task-pinned source IDs and provenance.", EmptyArgs, _sources, True, 30),
        ("workspace_write_candidate", "Save a scoped candidate; formal text requires separate user acceptance.", CandidateArgs, _candidate, False, 60),
        ("sandbox_execute", "Execute offline commands within the authorized candidate directory, at most 60 seconds.", CommandArgs, _command, False, 70),
        ("sandbox_write_file", "Write a UTF-8 task script or candidate file; no formal/input writes.", UploadArgs, _upload, False, 70),
        ("workspace_export", "Export a task artifact through the authenticated artifact endpoint.", ExportArgs, _export, False, 70),
        ("workspace_compile", "Only when the user explicitly requests compilation: compile the pinned LaTeX snapshot with XeLaTeX and no shell escape; preserve diagnostics. Never retry an unknown outcome before reconciliation.", CompileArgs, _compile, False, 210),
    ]
    for name, description, schema, handler, read_only, timeout in specs:
        registry.register(ToolSpec(name=name, description=description, args_schema=schema, handler=handler,
            read_only=read_only, requires_approval=False, idempotent=False, timeout_seconds=timeout,
            tags=("workspace",), retryable=False))
