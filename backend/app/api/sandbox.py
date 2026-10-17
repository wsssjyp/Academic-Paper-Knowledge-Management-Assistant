"""Opt-in user sandbox lifecycle, shared files and explicit project instructions."""
from pathlib import PurePosixPath

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth import get_current_user
from app.config import settings
from app.models.orm import User
from app.agent.tools.capabilities import ToolContext
from app.workspaces.service import workspace_service
from app.workspaces.shared import shared_files
from app.workspaces.instructions import project_instructions

router = APIRouter(prefix="/api/v2/sandbox", tags=["sandbox"])


def enabled():
    return settings.sandbox_enabled and getattr(settings, "sandbox_user_enabled", False)


def lifecycle_response(result):
    status = result.get("status") or result.get("state")
    if result.get("retained_operation_ids"):
        status = "unknown"
    return {**result, "status": status or "reconciled"}


def require_enabled():
    if not enabled():
        raise HTTPException(503, "User sandbox is disabled")


@router.get("")
async def status(user: User = Depends(get_current_user)):
    if not enabled():
        return {"status": "disabled", "enabled": False}
    from app.agent.sandbox import sandbox_manager
    return lifecycle_response(await sandbox_manager.status(ToolContext(user_id=user.id)))


@router.post("/{action}")
async def lifecycle(action: str, user: User = Depends(get_current_user)):
    if action not in {"prepare", "recycle", "reconcile"}:
        raise HTTPException(404, "Unknown sandbox operation")
    if not enabled():
        return {"status": "disabled", "enabled": False}
    from app.agent.sandbox import sandbox_manager, SandboxUnavailable, SandboxBusy
    try:
        from app.agent.service import agent_service
        await agent_service.initialize()
        context = ToolContext(user_id=user.id)
        method = getattr(sandbox_manager, "reconcile_user" if action == "reconcile" else action)
        return lifecycle_response(await method(context))
    except SandboxBusy as exc:
        raise HTTPException(423, str(exc)) from exc
    except SandboxUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/files")
async def files(user: User = Depends(get_current_user)):
    require_enabled()
    return shared_files.list(user.id)


@router.post("/files/upload")
async def upload(path: str = Form(...), version: str | None = Form(None), file: UploadFile = File(...), user: User = Depends(get_current_user)):
    require_enabled()
    data = await file.read(settings.workspace_max_material_bytes + 1)
    return await shared_files.put(user.id, path, data, version or None)


@router.get("/files/download")
async def download(path: str = Query(...), user: User = Depends(get_current_user)):
    require_enabled()
    data = shared_files.read(user.id, path)
    from urllib.parse import quote
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(PurePosixPath(path).name), "X-Content-Type-Options": "nosniff"})


class Rename(BaseModel):
    path: str
    target: str
    version: str = Field(min_length=1)


@router.post("/files/rename")
async def rename(request: Rename, user: User = Depends(get_current_user)):
    require_enabled()
    return await shared_files.rename(user.id, request.path, request.target, request.version)


@router.delete("/files")
async def delete(path: str, version: str, user: User = Depends(get_current_user)):
    require_enabled()
    await shared_files.delete(user.id, path, version)
    return {"status": "deleted"}


async def project(user_id, project_id):
    require_enabled()
    await workspace_service.validate_run(user_id, project_id)


@router.get("/projects/{project_id}/instructions")
async def preview_instructions(project_id: str, user: User = Depends(get_current_user)):
    await project(user.id, project_id)
    return project_instructions.preview(user.id, project_id)


@router.get("/projects/{project_id}/subtasks")
async def subtasks(project_id: str, user: User = Depends(get_current_user)):
    await project(user.id, project_id)
    from sqlalchemy import select
    from app.db import session_scope
    from app.models.subtask import AgentSubtask
    async with session_scope() as session:
        rows = (await session.scalars(select(AgentSubtask).where(AgentSubtask.user_id == user.id,
            AgentSubtask.project_id == project_id).order_by(AgentSubtask.created_at.desc()).limit(50))).all()
        result = []
        for row in rows:
            payload = row.result if isinstance(row.result, dict) else {}
            answer = payload.get("final_answer")
            summary = answer.get("summary", "") if isinstance(answer, dict) else answer if isinstance(answer, str) else ""
            result.append({"id": row.id, "parent_run_id": row.parent_run_id, "status": row.status, "summary": str(summary or "")})
        return result


class InstructionEdit(BaseModel):
    content: str = Field(max_length=100_000)
    revision: str | None = None


@router.put("/projects/{project_id}/instructions")
async def edit_instructions(project_id: str, request: InstructionEdit, user: User = Depends(get_current_user)):
    await project(user.id, project_id)
    return await project_instructions.edit(user.id, project_id, request.content, request.revision)


class InstructionPublish(BaseModel):
    revision: str = Field(min_length=1)
    confirmed: bool = False


@router.post("/projects/{project_id}/instructions/publish")
async def publish_instructions(project_id: str, request: InstructionPublish, user: User = Depends(get_current_user)):
    await project(user.id, project_id)
    return await project_instructions.publish(user.id, project_id, request.revision, request.confirmed)
