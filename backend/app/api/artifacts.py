"""Artifact download endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.db import get_session
from app.models.orm import User
from app.repositories.artifacts import artifact_repository

router = APIRouter(prefix="/api/v2/artifacts", tags=["artifacts"])


@router.get("/{artifact_id}")
@router.get("/{artifact_id}/download", include_in_schema=False)
async def download_artifact(
    artifact_id: str,
    download: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    artifact = await artifact_repository.get_for_user(
        session,
        artifact_id,
        current_user.id,
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    from app.repositories.conversation import conversation_repository
    if artifact.kind == "tool_result" and await conversation_repository.get_thread(session, artifact.thread_id, user_id=current_user.id) is None:
        raise HTTPException(status_code=404, detail="Artifact conversation not found")

    now = datetime.now(timezone.utc)
    if artifact.expires_at is not None and artifact.expires_at <= now:
        raise HTTPException(status_code=410, detail="Artifact expired")

    path = artifact_repository.resolved_path(artifact)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact content not found")

    headers = {
        "Cache-Control": "private, no-store" if artifact.kind == "tool_result" else "private, max-age=60",
        "X-Content-Type-Options": "nosniff",
    }
    if artifact.mime_type == "text/html":
        headers["Content-Security-Policy"] = "sandbox allow-scripts"
    filename = path.name
    return FileResponse(
        path,
        media_type=artifact.mime_type,
        filename=filename if download else None,
        headers=headers,
    )
