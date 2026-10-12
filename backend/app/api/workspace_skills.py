"""Authenticated skill draft review, activation and project version selection."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.agent.service import agent_service
from app.agent.skills.workspace import workspace_skill_service
from app.auth import get_current_user
from app.config import settings
from app.models.orm import User

router = APIRouter(prefix="/api/v2/workspace-skills", tags=["workspace-skills"])


class Confirm(BaseModel):
    confirmed: bool = False


class SelectRelease(Confirm):
    skill_id: str


async def _call(awaitable):
    try:
        return await awaitable
    except LookupError as exc:
        raise HTTPException(404, "Skill or project not found") from exc
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "Skill synchronization is unavailable or needs recovery") from exc


def _confirmed(payload: Confirm):
    if not payload.confirmed:
        raise HTTPException(400, "Review the manifest and confirm the selected immutable release")


@router.get("")
async def list_skills(user: User = Depends(get_current_user)):
    return await _call(workspace_skill_service.list(user.id))


@router.post("/upload", status_code=201)
async def upload_skill(file: UploadFile = File(...), user: User = Depends(get_current_user)):
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Upload a skill ZIP archive")
    data = await file.read(settings.workspace_skill_max_zip_bytes + 1)
    if len(data) > settings.workspace_skill_max_zip_bytes:
        raise HTTPException(413, "Skill archive exceeds the upload limit")
    import zipfile
    try:
        return await _call(workspace_skill_service.upload(user.id, data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "Invalid ZIP archive") from exc


@router.post("/{skill_id}/activate")
async def activate_skill(skill_id: str, payload: Confirm, user: User = Depends(get_current_user)):
    _confirmed(payload)
    return await _call(workspace_skill_service.activate(user.id, skill_id))


@router.get("/projects/{project_id}")
async def project_skills(project_id: str, user: User = Depends(get_current_user)):
    await agent_service.initialize()
    return await _call(workspace_skill_service.bindings(user.id, project_id))


@router.post("/projects/{project_id}/enable")
async def enable_skill(project_id: str, payload: SelectRelease, user: User = Depends(get_current_user)):
    _confirmed(payload)
    await agent_service.initialize()
    return await _call(workspace_skill_service.enable(user.id, project_id, payload.skill_id))


@router.post("/projects/{project_id}/rollback")
async def rollback_skill(project_id: str, payload: SelectRelease, user: User = Depends(get_current_user)):
    _confirmed(payload)
    await agent_service.initialize()
    return await _call(workspace_skill_service.rollback(user.id, project_id, payload.skill_id))
