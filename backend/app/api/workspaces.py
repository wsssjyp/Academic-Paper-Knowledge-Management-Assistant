"""User-owned project API. Physical paths are never response fields."""
from fastapi import APIRouter, Depends, UploadFile, File
from app.auth import get_current_user
from app.models.orm import User
from app.models.workspace import WorkspaceVersion, WorkspaceCandidate, WorkspaceMaterial, WorkspaceSource, WorkspaceOperation
from app.workspaces.schemas import ProjectCreate, FileEdit, CandidateCreate, SourceCreate, RestoreRequest
from app.workspaces.service import workspace_service as service
from app.workspaces.drafts import draft_service
from app.workspaces.schemas import DraftSave, DraftAction, DraftAccept, DraftMerge, ImportConfirm
from fastapi.responses import Response

router = APIRouter(prefix="/api/v2/workspaces", tags=["workspaces"])

@router.get("/{project_id}/draft")
async def draft(project_id: str, user: User = Depends(get_current_user)):
    return await draft_service.get(user.id, project_id)

@router.put("/{project_id}/draft")
async def save_draft(project_id: str, payload: DraftSave, user: User = Depends(get_current_user)):
    return await draft_service.save(user.id, project_id, payload)

@router.get("/{project_id}/draft/revisions/{revision}")
async def draft_revision(project_id: str, revision: int, user: User = Depends(get_current_user)):
    return await draft_service.get_revision(user.id, project_id, revision)

@router.post("/{project_id}/draft/accept")
async def accept_draft(project_id: str, payload: DraftAccept, user: User = Depends(get_current_user)):
    return await draft_service.accept(user.id, project_id, payload)

@router.post("/{project_id}/draft/discard")
async def discard_draft(project_id: str, payload: DraftAction, user: User = Depends(get_current_user)):
    return await draft_service.discard(user.id, project_id, payload.base_revision)

@router.post("/{project_id}/draft/rebase")
async def rebase_draft(project_id: str, payload: DraftAction, user: User = Depends(get_current_user)):
    return await draft_service.rebase(user.id, project_id, payload.base_revision)

@router.post("/{project_id}/draft/merge-candidate")
async def merge_candidate(project_id: str, payload: DraftMerge, user: User = Depends(get_current_user)):
    return await draft_service.merge_candidate(user.id, project_id, payload)

@router.post("/{project_id}/draft/imports", status_code=201)
async def import_preflight(project_id: str, files: list[UploadFile] = File(...), user: User = Depends(get_current_user)):
    return await draft_service.preflight(user.id, project_id, files)

@router.post("/{project_id}/draft/imports/{import_id}/confirm")
async def import_confirm(project_id: str, import_id: str, payload: ImportConfirm, user: User = Depends(get_current_user)):
    return await draft_service.confirm_import(user.id, project_id, import_id, payload)

@router.get("/{project_id}/draft/assets/{sha256}")
async def draft_asset(project_id: str, sha256: str, user: User = Depends(get_current_user)):
    return Response(await draft_service.asset_bytes(user.id, project_id, sha256), media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, immutable"})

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
