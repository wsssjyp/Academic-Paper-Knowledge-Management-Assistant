"""Artifact persistence and expiry operations."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Artifact


class ArtifactRepository:
    """Store artifact metadata while keeping binary content on disk."""

    async def create(
        self,
        session: AsyncSession,
        *,
        thread_id: str,
        run_id: str,
        user_id: str,
        path: str,
        kind: str = "report",
        mime_type: str = "application/json",
        size_bytes: int = 0,
        expires_at: datetime | None = None,
    ) -> Artifact:
        artifact = Artifact(
            thread_id=thread_id,
            run_id=run_id,
            user_id=user_id,
            kind=kind,
            path=path,
            mime_type=mime_type,
            size_bytes=max(0, size_bytes),
            expires_at=expires_at,
        )
        session.add(artifact)
        await session.flush()
        return artifact

    async def get(
        self,
        session: AsyncSession,
        artifact_id: str,
    ) -> Artifact | None:
        return await session.get(Artifact, artifact_id)

    async def get_for_user(
        self,
        session: AsyncSession,
        artifact_id: str,
        user_id: str,
    ) -> Artifact | None:
        result = await session.execute(
            select(Artifact).where(
                Artifact.id == artifact_id,
                Artifact.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def delete_expired(
        self,
        session: AsyncSession,
        *,
        now: datetime | None = None,
    ) -> list[Artifact]:
        cutoff = now or datetime.now(timezone.utc)
        result = await session.execute(
            select(Artifact).where(
                Artifact.expires_at.is_not(None),
                Artifact.expires_at <= cutoff,
            )
        )
        expired = list(result.scalars().all())
        for artifact in expired:
            await session.delete(artifact)
        return expired

    @staticmethod
    def metadata(artifact: Artifact) -> dict[str, Any]:
        return {
            "id": artifact.id,
            "thread_id": artifact.thread_id,
            "run_id": artifact.run_id,
            "kind": artifact.kind,
            "mime_type": artifact.mime_type,
            "size_bytes": artifact.size_bytes,
            "expires_at": artifact.expires_at,
            "created_at": artifact.created_at,
        }

    @staticmethod
    def resolved_path(artifact: Artifact) -> Path:
        return Path(artifact.path).resolve()


artifact_repository = ArtifactRepository()
