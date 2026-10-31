"""Workspace handlers. IDs come from trusted Runtime context, never model args."""
from fastapi import HTTPException
from app.workspaces.service import workspace_service
from app.workspaces.schemas import CandidateCreate

async def read_file(*, user_id: str, project_id: str, run_id: str, path: str):
    auth = await workspace_service.require_authorization(user_id, project_id, run_id)
    if "draft_files" in auth["scope"]:
        content = auth["scope"]["draft_files"].get(path)
        if content is None:
            raise HTTPException(404, "File not found")
        return {"path": path, "content": content, "version_id": auth["base_version_id"],
            "draft_revision": auth["scope"]["draft_revision"]}
    files = await workspace_service.files(user_id, project_id, auth["base_version_id"])
    for item in files:
        if item["path"] == path:
            return item
    raise HTTPException(404, "File not found")

async def write_candidate(*, user_id: str, project_id: str, run_id: str, path: str,
    content: str, missing_facts: list[str] | None = None, source_ids: list[str] | None = None,
    tool_call_id: str | None = None):
    auth = await workspace_service.require_authorization(user_id, project_id, run_id)
    payload = CandidateCreate(path=path, content=content, base_version_id=auth["base_version_id"],
        missing_facts=missing_facts or [], source_ids=source_ids or [])
    return await workspace_service.candidate(user_id, project_id, payload, run_id=run_id, tool_call_id=tool_call_id)

async def get_sources(*, user_id: str, project_id: str, run_id: str):
    auth = await workspace_service.require_authorization(user_id, project_id, run_id)
    from app.models.workspace import WorkspaceSource, WorkspaceMaterial
    papers = await workspace_service.list_records(user_id, project_id, WorkspaceSource)
    materials = await workspace_service.list_records(user_id, project_id, WorkspaceMaterial)
    return {"papers": [row for row in papers if row["id"] in auth["scope"].get("source_ids", [])],
        "materials": [row for row in materials if row["id"] in auth["scope"].get("attachment_ids", [])]}
