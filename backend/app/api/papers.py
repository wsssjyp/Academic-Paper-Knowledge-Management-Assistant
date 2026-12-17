"""Paper upload and management endpoints."""

from __future__ import annotations

import re
import asyncio
import tempfile
import errno
import logging
from uuid import uuid4
from fastapi.responses import FileResponse
from app.config import settings

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser, MultiPartException
from python_multipart.exceptions import MultipartParseError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError

from app.auth import get_current_user
from app.db import get_session, await_db_cleanup, session_scope
from app.models.orm import Upload, User
from app.models.task_dispatch import IngestionJob
from sqlalchemy import select
from app.repositories.paper import paper_repository, paper_to_dict
from app.schemas import PaperResponse, UploadAccepted
from app.services.ingestion import ingestion_service, UploadTooLarge
from app.services.vector_store import vector_store

logger = logging.getLogger(__name__)

class _UploadMultipartParser(MultiPartParser):
    """Keep Starlette's bounded spool in this upload root, without global state."""
    def __init__(self, *args, temp_root, limits, **kwargs):
        super().__init__(*args, **kwargs)
        self.temp_root = temp_root
        self.limits = limits
        self.header_bytes = 0
        self.file_bytes = 0

    def _count_header(self, start, end):
        self.header_bytes += end - start
        if self.header_bytes > 1024 * 1024:
            raise UploadTooLarge("multipart headers exceed the configured overhead limit")

    def on_header_field(self, data, start, end):
        self._count_header(start, end)
        super().on_header_field(data, start, end)

    def on_header_value(self, data, start, end):
        self._count_header(start, end)
        super().on_header_value(data, start, end)

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.file_bytes += end - start
            if self.file_bytes > self.limits.upload_bytes:
                raise UploadTooLarge("uploaded file exceeds the configured size limit")
        super().on_part_data(data, start, end)

    def on_headers_finished(self):
        super().on_headers_finished()
        if self._current_part.file is not None:
            previous = self._current_part.file.file
            replacement = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, dir=self.temp_root)
            self._current_part.file.file = replacement
            self._files_to_close_on_error[-1] = replacement
            previous.close()


router = APIRouter(prefix="/api/v2/papers", tags=["papers"])


@router.post("/upload", response_model=UploadAccepted, status_code=202)
async def upload_paper(
    request: Request,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> UploadAccepted:
    """Accept a PDF, persist it, and queue asynchronous ingestion."""
    if not settings.accept_new_uploads:
        raise HTTPException(503, "Paper upload is paused for maintenance")
    from app.services.parser_resources import resources, ParserLimits, ParserResourceError
    limits = ParserLimits.from_settings()
    upload_id = str(uuid4())
    # Authentication has completed. Return its connection before reading a slow body.
    await session.commit()
    admitted = False
    committed = False
    commit_attempted = False
    parser = None
    file_path = None
    lease = None
    lease_entered = False
    try:
        await resources.admit(upload_id, current_user.id, limits=limits)
        admitted = True
        lease = resources.upload_lease(upload_id)
        await lease.__aenter__()
        lease_entered = True
        ceiling = limits.upload_bytes + 1024 * 1024
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or int(length) > ceiling):
            raise HTTPException(413, "Upload request exceeds configured size limit")
        temp_root = settings.upload_path / ".tmp"
        await asyncio.to_thread(temp_root.mkdir, parents=True, exist_ok=True)
        async def bounded_body():
            total = 0
            stream = request.stream().__aiter__()
            while True:
                try:
                    async with asyncio.timeout(120):
                        block = await anext(stream)
                except StopAsyncIteration:
                    break
                except TimeoutError as exc:
                    raise HTTPException(408, "Upload idle timeout") from exc
                total += len(block)
                if total > ceiling:
                    raise HTTPException(413, "Upload request exceeds configured size limit")
                yield block
                # The multipart parser has now consumed this block. Bound
                # preambles/headers/trailers independently of the PDF payload.
                if parser is not None and total - parser.file_bytes > 1024 * 1024:
                    raise HTTPException(413, "Multipart overhead exceeds configured size limit")
        parser = _UploadMultipartParser(request.headers, bounded_body(), max_files=1, max_fields=0,
                                        temp_root=temp_root, limits=limits)
        form = await parser.parse()
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(422, "Exactly one PDF file is required")
        paper, upload_id, file_path = await ingestion_service.accept_upload(
            session,
            user_id=current_user.id,
            filename=file.filename or "paper.pdf",
            upload_file=file, upload_id=upload_id, limits=limits,
        )
        await resources.mark_queued(upload_id, session=session)
        commit_attempted = True
        await session.commit()
        committed = True
    except ParserResourceError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": str(exc)},
                            headers={"Retry-After": str(exc.retry_after)} if exc.retry_after else None) from exc
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except MultiPartException as exc:
        raise HTTPException(422, str(exc)) from exc
    except MultipartParseError as exc:
        raise HTTPException(413 if "header size" in str(exc).lower() else 422,
                            "Invalid or oversized multipart request") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, {"code": "upload_database_unavailable"}) from exc
    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail="Duplicate paper detected",
        ) from exc
    except ValueError as exc:
        logger.warning("upload_validation_failed upload_id=%s type=%s", upload_id, type(exc).__name__)
        raise HTTPException(status_code=422, detail={"code":"invalid_pdf", "message":"PDF validation failed"}) from exc
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
            raise HTTPException(507, {"code": "parser_insufficient_storage"}) from exc
        raise
    finally:
        async def cleanup():
            if parser is not None:
                for handle in parser._files_to_close_on_error:
                    handle.close()
            if lease_entered:
                await lease.__aexit__(None, None, None)
            if admitted and not committed:
                await session.rollback()
                if commit_attempted:
                    # A lost COMMIT response is ambiguous. Never remove a file
                    # which an atomically committed Upload/Outbox may reference.
                    try:
                        async with session_scope() as check:
                            persisted = await check.get(Upload, upload_id)
                        if persisted is not None:
                            return
                    except Exception:
                        logger.warning("upload_commit_unknown upload_id=%s", upload_id)
                        await resources.release(upload_id, keep_evidence=True)
                        return
                if file_path is not None:
                    from pathlib import Path
                    Path(file_path).unlink(missing_ok=True)
                await resources.release(upload_id)
        await await_db_cleanup(cleanup())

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
    progress = await ingestion_progress(session, [paper.paper_id for paper in papers])
    return [paper_to_dict(paper) | {"ingestion": progress.get(paper.paper_id)} for paper in papers]


@router.get("/{paper_id}", response_model=PaperResponse)
async def get_paper(
    paper_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    paper = await paper_repository.get(session, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    progress = await ingestion_progress(session, [paper_id])
    return paper_to_dict(paper) | {"ingestion": progress.get(paper_id)}


async def ingestion_progress(session: AsyncSession, paper_ids: list[str]) -> dict:
    if not paper_ids:
        return {}
    rows = (await session.execute(select(Upload.paper_id, IngestionJob).join(
        IngestionJob, IngestionJob.upload_id == Upload.id).where(
        Upload.paper_id.in_(paper_ids)).order_by(Upload.created_at.desc()))).all()
    from app.models.parsing import ParseBatch
    from sqlalchemy import func, case
    upload_ids = [job.upload_id for _, job in rows]
    counts = (await session.execute(select(ParseBatch.upload_id, func.count(ParseBatch.id),
        func.sum(case((ParseBatch.state == "done", 1), else_=0)))
        .where(ParseBatch.upload_id.in_(upload_ids)).group_by(ParseBatch.upload_id))).all() if upload_ids else []
    batch_counts = {upload_id: (total, completed) for upload_id, total, completed in counts}
    result = {}
    for paper_id, job in rows:
        result.setdefault(paper_id, {
            "stage": job.stage, "attempts": job.attempts,
            "batches_total": batch_counts.get(job.upload_id, (0, 0))[0],
            "batches_completed": batch_counts.get(job.upload_id, (0, 0))[1],
            "next_retry_at": job.next_at if job.status == "queued" and job.error_code else None,
            "error_code": job.error_code,
        })
    return result


@router.delete("/{paper_id}", status_code=204)
async def delete_paper(
    paper_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> None:
    paper = await paper_repository.get(session, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    from app.services.ingestion_claim import paper_claim
    async with paper_claim(paper_id, wait=False) as claimed:
        if not claimed:
            raise HTTPException(409, "Paper ingestion is active")
        try:
            await vector_store.delete_paper(session, paper_id)
        except Exception as exc:
            raise HTTPException(502, "Failed to remove paper from the vector index.") from exc
        if not await paper_repository.delete(session, paper_id):
            raise HTTPException(404, "Paper not found")
        from app.services.graph_sync import record_paper_change

        await record_paper_change(session, paper_id)
        await session.commit()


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



@router.get("/{paper_id}/assets/{asset_id}")
async def get_paper_asset(
    paper_id: str,
    asset_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """Serve persisted raster assets under the shared library login policy."""
    if not re.fullmatch(r"[a-f0-9]{64}", paper_id):
        raise HTTPException(status_code=404, detail="Paper asset not found")
    if not re.fullmatch(r"[a-f0-9]{64}\.(?:png|jpg|jpeg|webp|gif)", asset_id):
        raise HTTPException(status_code=404, detail="Paper asset not found")
    if await paper_repository.get(session, paper_id) is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    root = (settings.upload_path / "parsed" / paper_id / "assets").resolve()
    path = (root / asset_id).resolve()
    if path.parent != root or not path.is_file():
        raise HTTPException(status_code=404, detail="Paper asset not found")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})
