"""User-owned project API. Physical paths are never response fields."""
from fastapi import APIRouter, Depends, UploadFile, File
from app.auth import get_current_user
from app.models.orm import User
from app.models.workspace import WorkspaceVersion, WorkspaceCandidate, WorkspaceMaterial, WorkspaceSource, WorkspaceOperation
from app.workspaces.schemas import ProjectCreate, FileEdit, CandidateCreate, SourceCreate, RestoreRequest
from app.workspaces.service import workspace_service as service

router = APIRouter(prefix="/api/v2/workspaces", tags=["workspaces"])

@router.get("")
async def projects(user: User = Depends(get_current_user)):
    return await service.list_projects(user.id)

@router.post("", status_code=201)
async def create(payload: ProjectCreate, user: User = Depends(get_current_user)):
    return await service.create_project(user.id, payload.name)

@router.get("/{project_id}")
async def project(project_id: str, user: User = Depends(get_current_user)):
    return await service.get_project(user.id, project_id)

@router.get("/{project_id}/materials")
async def materials(project_id: str, user: User = Depends(get_current_user)):
    return await service.list_records(user.id, project_id, WorkspaceMaterial)

@router.post("/{project_id}/materials", status_code=201)
async def material(project_id: str, file: UploadFile = File(...), user: User = Depends(get_current_user)):
    return await service.upload_material(user.id, project_id, file)

@router.get("/{project_id}/sources")
async def sources(project_id: str, user: User = Depends(get_current_user)):
    return await service.list_records(user.id, project_id, WorkspaceSource)

@router.post("/{project_id}/sources", status_code=201)
async def source(project_id: str, payload: SourceCreate, user: User = Depends(get_current_user)):
    return await service.add_source(user.id, project_id, payload)

@router.get("/{project_id}/files")
async def files(project_id: str, user: User = Depends(get_current_user)):
    return await service.files(user.id, project_id)

@router.put("/{project_id}/files")
async def edit(project_id: str, payload: FileEdit, user: User = Depends(get_current_user)):
    return await service.edit(user.id, project_id, payload)

@router.get("/{project_id}/candidates")
async def candidates(project_id: str, user: User = Depends(get_current_user)):
    return await service.list_records(user.id, project_id, WorkspaceCandidate)

@router.post("/{project_id}/candidates", status_code=201)
async def candidate(project_id: str, payload: CandidateCreate, user: User = Depends(get_current_user)):
    return await service.candidate(user.id, project_id, payload)

@router.post("/{project_id}/candidates/{candidate_id}/accept")
async def accept(project_id: str, candidate_id: str, user: User = Depends(get_current_user)):
    return await service.decide_candidate(user.id, project_id, candidate_id, True)

@router.post("/{project_id}/candidates/{candidate_id}/reject")
async def reject(project_id: str, candidate_id: str, user: User = Depends(get_current_user)):
    return await service.decide_candidate(user.id, project_id, candidate_id, False)

@router.get("/{project_id}/versions")
async def versions(project_id: str, user: User = Depends(get_current_user)):
    rows = await service.list_records(user.id, project_id, WorkspaceVersion)
    return [{key: value for key, value in row.items() if key != "files"} for row in rows]

@router.get("/{project_id}/versions/{version_id}/files")
async def version_files(project_id: str, version_id: str, user: User = Depends(get_current_user)):
    return await service.files(user.id, project_id, version_id)

@router.post("/{project_id}/versions/{version_id}/restore")
async def restore(project_id: str, version_id: str, payload: RestoreRequest, user: User = Depends(get_current_user)):
    return await service.restore(user.id, project_id, version_id, payload.base_version_id)

@router.get("/{project_id}/operations")
async def operations(project_id: str, user: User = Depends(get_current_user)):
    return await service.list_records(user.id, project_id, WorkspaceOperation)
