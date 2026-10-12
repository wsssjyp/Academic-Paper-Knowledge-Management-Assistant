"""Optional prewarming and explicit reconciliation without executing a Run."""
from fastapi import APIRouter, Depends, HTTPException

from app.auth import get_current_user
from app.config import settings
from app.models.orm import User
from app.agent.service import agent_service
from app.agent.tools.capabilities import ToolContext
from app.workspaces.service import workspace_service

router = APIRouter(prefix="/api/v2/workspaces", tags=["workspaces"])


@router.post("/{project_id}/prepare")
async def prepare_project(project_id: str, user: User = Depends(get_current_user)):
    await workspace_service.validate_run(user.id, project_id)
    if not settings.sandbox_enabled:
        return {"status": "disabled", "project_id": project_id}
    await agent_service.initialize()
    from app.agent.sandbox import SandboxUnavailable, sandbox_manager
    from app.agent.skills.workspace import workspace_skill_service
    from app.workspaces.service import user_execution_lock
    try:
        async with user_execution_lock(user.id):
            snapshot = await workspace_service.snapshot(user.id, project_id)
            pins = await workspace_skill_service.pin_project_versions(user.id, project_id)
            snapshot["skills"] = await workspace_skill_service.resolve_pinned(user.id, pins)
            await sandbox_manager.prewarm(ToolContext(user_id=user.id, project_id=project_id), snapshot)
        return {"status": "prepared", "project_id": project_id}
    except SandboxUnavailable as exc:
        raise HTTPException(503, "The project execution environment is unavailable") from exc


@router.post("/{project_id}/reconcile")
async def reconcile_project(project_id: str, user: User = Depends(get_current_user)):
    await workspace_service.validate_run(user.id, project_id)
    await agent_service.initialize()
    from app.workspaces.service import user_execution_lock
    async with user_execution_lock(user.id):
        await workspace_service.sync_store(user.id, project_id)
        from app.agent.skills.workspace import workspace_skill_service
        await workspace_skill_service.recover(user.id, project_id)
        await workspace_service.snapshot(user.id, project_id)
        sandbox_recovery = {"status": "disabled"}
        if settings.sandbox_enabled:
            from app.agent.sandbox import sandbox_manager
            sandbox_recovery = await sandbox_manager.reconcile_user(ToolContext(user_id=user.id, project_id=project_id))
    return {"status": "reconciled", "project_id": project_id, "sandbox": sandbox_recovery}
