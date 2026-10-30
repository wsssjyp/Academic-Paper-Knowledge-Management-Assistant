"""Asynchronous PDF ingestion pipeline."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from app.models.orm import Upload, Paper

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.mineru import inspect_pdf, parse_document
from app.services.semantic_chunking import enrich_paper
from app.services.tag_extractor import extract_tags
from app.db import session_scope
from app.repositories.paper import PaperRepository, paper_repository
from app.services.redis_streams import publish
from app.services.vector_store import VectorStore, vector_store

logger = logging.getLogger(__name__)


class IngestionService:
    """Accept uploads and process them independently of the HTTP request."""

    def __init__(
        self,
        *,
        papers: PaperRepository = paper_repository,
        vectors: VectorStore = vector_store,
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
                inspect_pdf,
                temp_path,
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
        await self._papers.update_upload(session, upload_id, paper_id=paper.paper_id)
        return paper, upload_id, str(final_path)

    async def recover_pending(self) -> int:
        """Redeliver interrupted uploads; the manifest resumes known remote tasks."""
        async with session_scope() as session:
            rows = (await session.execute(
                select(Upload.paper_id, Upload.id, Upload.file_path)
                .join(Paper, Paper.paper_id == Upload.paper_id)
                .where(Upload.status.in_(["queued", "processing"]), Paper.status != "ready")
            )).all()
        for paper_id, upload_id, path in rows:
            await self.enqueue(paper_id, upload_id, path)
        return len(rows)

    async def process(self, paper_id: str, upload_id: str, file_path: str) -> None:
        """Serialize deliveries of the same source without a database transaction."""
        from app.services.ingestion_claim import paper_claim
        async with paper_claim(paper_id):
            await self._process(paper_id, upload_id, file_path)

    async def _process(self, paper_id: str, upload_id: str, file_path: str) -> None:
        """Extract tags, write graph relations, and index vectors."""
        path = Path(file_path)
        try:
            async with session_scope() as session:
                # A deleted source or an already completed delivery must never
                # recreate a paper from a stale Redis message.
                existing = await self._papers.get(session, paper_id)
                if existing is None or existing.status == "ready":
                    return
                await self._papers.update_upload(session, upload_id, status="processing")
            parsed = await parse_document(path)
            if parsed.paper_id != paper_id:
                raise ValueError("original PDF identity changed after upload")
            parsed = await enrich_paper(parsed)
            if not parsed.chunks:
                raise ValueError("MinerU returned no indexable paper content")
            parsed.tags = await asyncio.to_thread(extract_tags, parsed)
            async with session_scope() as session:
                existing = await self._papers.get(session, paper_id)
                if existing is None:
                    return
                paper = await self._papers.upsert_paper(session, parsed, status="indexing")
                await self._papers.replace_relations(session, paper, parsed.tags)
                await self._papers.replace_chunks(session, parsed)
            async with session_scope() as session:
                await self._vectors.index_paper(session, parsed)
            async with session_scope() as session:
                paper = await self._papers.get(session, paper_id)
                if paper is None:
                    return
                paper.status = "ready"
                paper.error = None
                await self._papers.update_upload(
                    session, upload_id, paper_id=paper_id, status="ready", error="",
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

