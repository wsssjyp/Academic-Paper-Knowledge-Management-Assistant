"""Asynchronous PDF ingestion pipeline for v2."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.parser import parse_pdf
from app.services.tag_extractor import extract_tags
from app.v2.db import session_scope
from app.v2.repositories.paper import PaperRepository, paper_repository
from app.v2.services.redis_streams import publish
from app.v2.services.vector_store import V2VectorStore, vector_store_v2

logger = logging.getLogger(__name__)


class IngestionService:
    """Accept uploads and process them independently of the HTTP request."""

    def __init__(
        self,
        *,
        papers: PaperRepository = paper_repository,
        vectors: V2VectorStore = vector_store_v2,
    ) -> None:
        self._papers = papers
        self._vectors = vectors

    async def accept_upload(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        filename: str,
        content: bytes,
    ) -> tuple[ParsedPaper, str, str]:
        """Persist the file and queue ingestion, returning paper/upload ids."""
        if not content:
            raise ValueError("uploaded file is empty")
        if len(content) > settings.max_upload_bytes:
            raise ValueError("uploaded file exceeds the configured size limit")
        if not filename.lower().endswith(".pdf"):
            raise ValueError("file must have a .pdf extension")

        settings.upload_path.mkdir(parents=True, exist_ok=True)
        upload_id = str(uuid4())
        temp_path = settings.upload_path / f"{upload_id}.pdf"
        await asyncio.to_thread(temp_path.write_bytes, content)
        try:
            paper = await asyncio.to_thread(
                parse_pdf,
                temp_path,
                max_chars=settings.chunk_max_chars,
                overlap=settings.chunk_overlap,
            )
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

        existing = await self._papers.find_by_dedup(session, paper.dedup_key)
        if existing is not None:
            temp_path.unlink(missing_ok=True)
            raise FileExistsError(existing.paper_id)

        final_path = settings.upload_path / f"{paper.paper_id}.pdf"
        if final_path.exists():
            temp_path.unlink(missing_ok=True)
            raise FileExistsError(paper.paper_id)
        await asyncio.to_thread(temp_path.rename, final_path)
        paper.filename = final_path.name
        await self._papers.upsert_paper(session, paper, status="queued")
        await self._papers.create_upload(
            session,
            user_id=user_id,
            filename=filename,
            file_path=str(final_path),
            upload_id=upload_id,
        )
        return paper, upload_id, str(final_path)

    async def process(self, paper_id: str, upload_id: str, file_path: str) -> None:
        """Extract tags, write graph relations, and index vectors."""
        path = Path(file_path)
        try:
            async with session_scope() as session:
                await self._papers.update_upload(
                    session,
                    upload_id,
                    status="processing",
                )
                parsed = await asyncio.to_thread(
                    parse_pdf,
                    path,
                    max_chars=settings.chunk_max_chars,
                    overlap=settings.chunk_overlap,
                )
                tags = await asyncio.to_thread(extract_tags, parsed)
                parsed.tags = tags
                paper = await self._papers.save_tags(
                    session,
                    paper_id,
                    tags,
                    status="indexing",
                )
                await self._papers.replace_relations(session, paper, tags)
                await self._papers.replace_chunks(session, parsed)
                await self._vectors.index_paper(session, parsed)
                paper.status = "ready"
                await self._papers.update_upload(
                    session,
                    upload_id,
                    paper_id=paper_id,
                    status="ready",
                )
        except Exception as exc:
            logger.exception("ingestion failed paper_id=%s", paper_id)
            async with session_scope() as session:
                await self._papers.mark_failed(session, paper_id, str(exc))
                await self._papers.update_upload(
                    session,
                    upload_id,
                    status="failed",
                    error=str(exc),
                )
            raise

    async def enqueue(self, paper_id: str, upload_id: str, file_path: str) -> str:
        return await publish(
            settings.paper_ingestion_stream,
            {
                "paper_id": paper_id,
                "upload_id": upload_id,
                "file_path": file_path,
            },
        )

    async def handle_stream_payload(self, payload: dict) -> None:
        await self.process(
            str(payload["paper_id"]),
            str(payload["upload_id"]),
            str(payload["file_path"]),
        )


ingestion_service = IngestionService()

