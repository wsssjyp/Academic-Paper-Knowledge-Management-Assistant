"""Artifact download endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.auth import get_current_user
from app.v2.db import get_session
from app.v2.models import User
from app.v2.repositories.artifacts import artifact_repository

router = APIRouter(prefix="/api/v2/artifacts", tags=["artifacts"])


@router.get("/{artifact_id}")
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

    now = datetime.now(timezone.utc)
    if artifact.expires_at is not None and artifact.expires_at <= now:
        raise HTTPException(status_code=410, detail="Artifact expired")

    path = artifact_repository.resolved_path(artifact)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact content not found")

    headers = {
        "Cache-Control": "private, max-age=60",
        "X-Content-Type-Options": "nosniff",
    }
    if artifact.mime_type == "text/html":
        headers["Content-Security-Policy"] = "sandbox allow-scripts"
    filename = f"{artifact.id}.{artifact.kind}"
    return FileResponse(
        path,
        media_type=artifact.mime_type,
        filename=filename if download else None,
        headers=headers,
    )
