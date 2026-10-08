"""Paper upload and management endpoints for v2."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.auth import get_current_user
from app.v2.db import get_session
from app.v2.models import User
from app.v2.repositories.paper import paper_repository, paper_to_dict
from app.v2.schemas import PaperResponse, UploadAccepted
from app.v2.services.ingestion import ingestion_service
from app.v2.services.vector_store import vector_store_v2

router = APIRouter(prefix="/api/v2/papers", tags=["papers"])


@router.post("/upload", response_model=UploadAccepted, status_code=202)
async def upload_paper(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> UploadAccepted:
    """Accept a PDF, persist it, and queue asynchronous ingestion."""
    content = await file.read()
    try:
        paper, upload_id, file_path = await ingestion_service.accept_upload(
            session,
            user_id=current_user.id,
            filename=file.filename or "paper.pdf",
            content=content,
        )
        await session.commit()
        try:
            await ingestion_service.enqueue(paper.paper_id, upload_id, file_path)
        except Exception as exc:
            await paper_repository.update_upload(
                session,
                upload_id,
                status="failed",
                error=f"failed to enqueue ingestion: {exc}",
            )
            await session.commit()
            raise HTTPException(
                status_code=503,
                detail="Ingestion queue is unavailable.",
            ) from exc
    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Duplicate paper detected: {exc}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return UploadAccepted(
        upload_id=upload_id,
        paper_id=paper.paper_id,
        status="queued",
    )


@router.get("", response_model=list[PaperResponse])
async def list_papers(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    papers = await paper_repository.list(session)
    return [paper_to_dict(paper) for paper in papers]


@router.get("/{paper_id}", response_model=PaperResponse)
async def get_paper(
    paper_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    paper = await paper_repository.get(session, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    return paper_to_dict(paper)


@router.delete("/{paper_id}", status_code=204)
async def delete_paper(
    paper_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> None:
    paper = await paper_repository.get(session, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    try:
        await vector_store_v2.delete_paper(session, paper_id)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Failed to remove paper from the vector index.",
        ) from exc
    deleted = await paper_repository.delete(session, paper_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Paper not found")


@router.get("/{paper_id}/graph")
async def get_paper_graph(
    paper_id: str,
    depth: int = 2,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    if depth < 1 or depth > 3:
        raise HTTPException(status_code=422, detail="depth must be between 1 and 3")
    return await paper_repository.graph_subgraph(
        session,
        paper_id,
        depth=depth,
    )

