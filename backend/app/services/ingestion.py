"""Asynchronous PDF ingestion pipeline."""

from __future__ import annotations

import asyncio
import logging
import json
import os
import hashlib
import io
import time
from datetime import timedelta

import httpx
from sqlalchemy.exc import OperationalError
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from app.models.orm import Upload, Paper, utcnow
from app.models.task_dispatch import IngestionJob
from app.services.task_dispatch import PAPER, PAPER_PARSE, consume_intent, schedule, schedule_diagnostic

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.mineru import inspect_pdf, parse_document
from app.services.semantic_chunking import enrich_paper
from app.services.tag_extractor import extract_tags
from app.db import session_scope
from app.repositories.paper import PaperRepository, paper_repository
from app.services.vector_store import VectorStore, vector_store

logger = logging.getLogger(__name__)


class UploadTooLarge(ValueError):
    pass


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
        self, session: AsyncSession, *, user_id: str, filename: str,
        upload_file=None, upload_id: str | None = None, limits=None,
        content: bytes | None = None,
    ) -> tuple[ParsedPaper, str, str]:
        """Copy a bounded upload to disk; the bytes adapter is for legacy callers."""
        from app.services.pdf_process import run_pdf
        if not filename.lower().endswith(".pdf"):
            raise ValueError("file must have a .pdf extension")
        ceiling = limits.upload_bytes if limits is not None else settings.max_upload_bytes
        settings.upload_path.mkdir(parents=True, exist_ok=True)
        upload_id = upload_id or str(uuid4())
        temp_path = settings.upload_path / f"{upload_id}.pdf.part"
        digest, total = hashlib.sha256(), 0
        source = upload_file or io.BytesIO(content or b"")
        created_path = None
        try:
            with temp_path.open("xb") as target:
                while True:
                    block = await source.read(1024 * 1024) if upload_file is not None else source.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > ceiling:
                        raise UploadTooLarge("uploaded file exceeds the configured size limit")
                    digest.update(block)
                    await asyncio.to_thread(target.write, block)
                await asyncio.to_thread(target.flush)
                await asyncio.to_thread(os.fsync, target.fileno())
            if not total:
                raise ValueError("uploaded file is empty")
            paper = await run_pdf("inspect", temp_path, limits=limits)
            if paper.file_hash != digest.hexdigest():
                raise ValueError("uploaded file identity changed")
            # The native inspection does not hold a transaction or a checked-out
            # connection. Serialize final registration using the original identity.
            from app.services.ingestion_claim import paper_claim
            async with paper_claim(paper.paper_id):
                existing = await self._papers.find_by_dedup(session, paper.dedup_key)
                if existing is not None:
                    raise FileExistsError(existing.paper_id)
                # A fenced abandoned admission can remove its exact original even
                # if the process died after rename and before the SQL commit.
                # The paper identity remains the SHA-256 of the original bytes.
                final_path = settings.upload_path / f"{upload_id}.pdf"
                if final_path.exists():
                    raise FileExistsError(paper.paper_id)
                await asyncio.to_thread(temp_path.rename, final_path)
                created_path = final_path
                paper.filename = final_path.name
                await self._papers.upsert_paper(session, paper, status="queued")
                await self._papers.create_upload(session, user_id=user_id, filename=filename,
                    file_path=str(final_path), upload_id=upload_id)
                await self._papers.update_upload(session, upload_id, paper_id=paper.paper_id)
                session.add(IngestionJob(upload_id=upload_id))
                await schedule(session, "paper_parse", upload_id)
            return paper, upload_id, str(final_path)
        except BaseException:
            if created_path is not None:
                created_path.unlink(missing_ok=True)
            raise
        finally:
            temp_path.unlink(missing_ok=True)

    async def recover_pending(self) -> int:
        """Repair legacy queued rows and attempts abandoned by a dead worker."""
        from app.services.ingestion_claim import paper_claim
        async with session_scope() as session:
            rows = (await session.execute(select(Upload.id, Upload.paper_id)
                .join(Paper, Paper.paper_id == Upload.paper_id)
                .outerjoin(IngestionJob, IngestionJob.upload_id == Upload.id)
                .where(Upload.status.in_(["queued", "processing"]), Paper.status != "ready",
                       (IngestionJob.upload_id.is_(None) | (IngestionJob.status == "running")))
                .order_by(Upload.id))).all()
        recovered = 0
        for upload_id, paper_id in rows:
            async with paper_claim(paper_id, wait=False) as claimed:
                if not claimed:
                    continue
                async with session_scope() as session:
                    upload = await session.get(Upload, upload_id)
                    job = await session.get(IngestionJob, upload_id)
                    if not upload or not upload.paper_id or upload.status not in {"queued", "processing"}:
                        continue
                    if job is None:
                        session.add(IngestionJob(upload_id=upload_id))
                        await schedule(session, "paper_parse", upload_id)
                    elif job.status == "running":
                        await self._finish_failure(session, job, upload, "worker_interrupted", True)
                    else:
                        continue
                    recovered += 1
        return recovered

    async def _finish_failure(self, session, job, upload, code, retryable):
        job.error_code = code
        if retryable and job.attempts < 4:
            job.status = "queued"
            job.next_at = utcnow() + timedelta(seconds=(30, 120, 600)[max(0, job.attempts - 1)])
            await self._papers.update_upload(session, upload.id, status="queued", error=code)
            await schedule(session, "paper_parse" if job.stage == "parse" else "paper", upload.id, when=job.next_at)
        else:
            job.status = "failed"
            await self._papers.mark_failed(session, upload.paper_id, code)
            await self._papers.update_upload(session, upload.id, status="failed", error=code)
            if retryable or code == "mineru_submission_unknown":
                await schedule_diagnostic(session, PAPER_PARSE if job.stage == "parse" else PAPER, upload.id, stage=job.stage, error_code=code)

    def _snapshot(self, upload_id, kind):
        return settings.upload_path / "ingestion" / upload_id / f"{kind}.json"

    @staticmethod
    def _write_snapshot(path, parsed):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            from app.services.parse_artifact import ParseArtifact
            key = "artifact" if isinstance(parsed, ParseArtifact) else "paper"
            json.dump({"version": 2 if key == "artifact" else 1, key: parsed.model_dump(mode="json")}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)

    @staticmethod
    def _read_snapshot(path, paper_id, file_hash):
        # Legacy snapshots can contain plaintext/chunks; reject before allocating.
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("ingestion snapshot exceeds byte limit")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        if envelope.get("version") == 2:
            from app.services.parse_artifact import ParseArtifact
            artifact = ParseArtifact.model_validate(envelope["artifact"])
            parsed = artifact.load_paper()
        else:
            parsed = ParsedPaper.model_validate(envelope["paper"])
            if len(parsed.full_text.encode("utf-8")) > settings.parser_markdown_bytes:
                raise ValueError("legacy ingestion Markdown exceeds byte limit")
        if envelope["version"] not in (1, 2) or parsed.paper_id != paper_id or parsed.file_hash != file_hash:
            raise ValueError("invalid ingestion snapshot")
        return parsed

    async def handle_parse_dispatch(self, dispatch_id, acknowledge=None):
        return await self.handle_dispatch(dispatch_id, acknowledge, kind="paper_parse")

    async def handle_dispatch(self, dispatch_id, acknowledge=None, *, kind="paper"):

        from app.services.ingestion_claim import paper_claim
        async with session_scope() as session:
            intent = await consume_intent(session, kind, dispatch_id, lock=False)
            upload = await session.get(Upload, intent.target_id) if intent else None
            paper_id = upload.paper_id if upload else None
        if not paper_id:
            async with session_scope() as session:
                intent = await consume_intent(session, kind, dispatch_id)
                if intent:
                    intent.consumed_at = utcnow()
            return
        async with paper_claim(paper_id):
            async with session_scope() as session:
                intent = await consume_intent(session, kind, dispatch_id)
                if not intent or intent.routing_blocked:
                    return
                job = await session.get(IngestionJob, intent.target_id)
                upload = await session.get(Upload, intent.target_id)
                paper = await self._papers.get(session, paper_id)
                if not job or not upload or upload.paper_id != paper_id or not paper or job.status != "queued":
                    intent.consumed_at = utcnow()
                    return
                if job.next_at > utcnow():
                    intent.next_at = job.next_at
                    return
                if (kind == "paper" and job.stage == "parse") or (kind == "paper_parse" and job.stage != "parse"):
                    intent.consumed_at = utcnow()
                    await schedule(session, "paper_parse" if job.stage == "parse" else "paper", upload.id)
                    return
                intent.consumed_at = utcnow()
                job.status = "running"
                job.attempts += 1
                accepted_at = getattr(intent, "created_at", None)
                queue_wait = max(0.0, (utcnow() - accepted_at).total_seconds()) if accepted_at else 0.0
                logger.info("ingestion_started upload_id=%s stage=%s attempt=%s queue_wait_seconds=%.3f",
                            upload.id, job.stage, job.attempts, queue_wait)
                upload_id, source, file_hash = upload.id, upload.file_path, paper.file_hash
                await self._papers.update_upload(session, upload_id, status="processing")
                if job.stage != "index":
                    paper.status = "processing"
            try:
                if job.stage == "parse":
                    from app.services.parser_resources import resources
                    try:
                        limits = await resources.get_limits(upload_id)
                    except Exception as admission_error:
                        if getattr(admission_error, "code", "") != "parser_admission_missing":
                            raise
                        # Explicitly adopt legacy uploads under the same durable quotas.
                        reservation = await resources.adopt_existing(upload_id, upload.user_id)
                        limits = await resources.get_limits(upload_id)
                        await resources.mark_queued(upload_id)
                    await self._run_stages(paper_id, upload_id, Path(source), file_hash,
                                           handoff=True, limits=limits)
                else:
                    await self._run_stages(paper_id, upload_id, Path(source), file_hash)
                    from app.services.parser_resources import resources
                    try:
                        await resources.release(upload_id)
                    except Exception:
                        logger.exception("ready_resource_release_failed upload_id=%s", upload_id)
            except Exception as exc:
                from app.services.parser_resources import ParserResourceError
                if isinstance(exc, ParserResourceError) and exc.status_code == 429:
                    async with session_scope() as session:
                        waiting = await session.get(IngestionJob, upload_id)
                        waiting.status = "queued"
                        waiting.attempts = max(0, waiting.attempts - 1)
                        waiting.error_code = exc.code
                        waiting.next_at = utcnow() + timedelta(seconds=max(1, exc.retry_after or 5))
                        await self._papers.update_upload(session, upload_id, status="queued", error=exc.code)
                        await schedule(session, "paper_parse" if waiting.stage == "parse" else "paper", upload_id, when=waiting.next_at)
                    return
                retryable = (
                    isinstance(exc, (TimeoutError, httpx.TransportError, OperationalError,
                                     ResponseHandlingException))
                    or getattr(getattr(exc, "response", None), "status_code", 0) in (408, 429, 500, 502, 503, 504)
                    or getattr(exc, "status_code", 0) in (408, 429, 500, 502, 503, 504)
                )
                if isinstance(exc, UnexpectedResponse):
                    retryable = exc.status_code in (408, 429, 500, 502, 503, 504)
                code = getattr(exc, "parser_error_code", getattr(exc, "code", "temporary_dependency" if retryable else "invalid_or_unrecoverable"))
                keep_evidence = bool(getattr(exc, "keep_evidence", False))
                if "submission outcome unknown" in str(exc):
                    code, retryable = "mineru_submission_unknown", False
                if keep_evidence:
                    retryable = False
                logger.warning("ingestion_failed upload_id=%s code=%s type=%s", upload_id, code, type(exc).__name__)
                async with session_scope() as session:
                    job = await session.get(IngestionJob, upload_id)
                    upload = await session.get(Upload, upload_id)
                    await self._finish_failure(session, job, upload, code, retryable)
                    terminal = job.status == "failed"
                if terminal:
                    from app.services.parser_resources import resources
                    await resources.release(upload_id, keep_evidence=keep_evidence or code == "mineru_submission_unknown")

    async def _run_stages(self, paper_id, upload_id, source, file_hash, *, handoff=False, limits=None):
        while True:
            async with session_scope() as session:
                job = await session.get(IngestionJob, upload_id)
                stage = job.stage
            stage_started = time.monotonic()
            stage_attempt = getattr(job, "attempts", 0)
            try:
                if stage == "parse":
                    path = self._snapshot(upload_id, "parsed")
                    if path.exists():
                        await asyncio.to_thread(self._read_snapshot, path, paper_id, file_hash)
                    else:
                        parsed = await parse_document(source, upload_id=upload_id, limits=limits) if handoff else await parse_document(source)
                        if parsed.paper_id != paper_id or parsed.file_hash != file_hash:
                            raise ValueError("original PDF identity changed after upload")
                        await asyncio.to_thread(self._write_snapshot, path, parsed)
                    # Durable artifact references remain; only reproducible PDF/raw intermediates go.
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    if envelope.get("version") == 2:
                        from app.services.parse_artifact import ParseArtifact
                        artifact = ParseArtifact.model_validate(envelope["artifact"])
                        if handoff:
                            from app.services.parser_resources import resources
                            # Keep free-space accounting safe across a crash
                            # immediately after intermediate files are removed.
                            await resources.set_usage(upload_id, 0)
                        await asyncio.to_thread(artifact.cleanup_intermediates)
                        if handoff:
                            from app.services.mineru import _check_workspace
                            used = await asyncio.to_thread(_check_workspace,
                                Path(artifact.manifest_ref).parent, source, limits.workspace_bytes)
                            used += sum(file.stat().st_size for file in path.parent.iterdir() if file.is_file())
                            await resources.set_usage(upload_id, used)
                elif stage == "enrich":
                    path = self._snapshot(upload_id, "prepared")
                    if not path.exists():
                        parsed = await asyncio.to_thread(self._read_snapshot, self._snapshot(upload_id, "parsed"), paper_id, file_hash)
                        parsed = await enrich_paper(parsed)
                        if not parsed.chunks:
                            raise ValueError("no indexable paper content")
                        parsed.tags = await asyncio.to_thread(extract_tags, parsed)
                        await asyncio.to_thread(self._write_snapshot, path, parsed)
                    else:
                        await asyncio.to_thread(self._read_snapshot, path, paper_id, file_hash)
                else:
                    parsed = await asyncio.to_thread(self._read_snapshot, self._snapshot(upload_id, "prepared"), paper_id, file_hash)
                    if stage == "index":
                        async with session_scope() as session:
                            await self._vectors.index_paper(session, parsed)
                async with session_scope() as session:
                    job = await session.get(IngestionJob, upload_id)
                    if stage == "persist":
                        paper = await self._papers.upsert_paper(session, parsed, status="indexing")
                        await self._papers.replace_relations(session, paper, parsed.tags)
                        await self._papers.replace_chunks(session, parsed)
                    if stage == "index":
                        paper = await self._papers.get(session, paper_id)
                        paper.status, paper.error = "ready", None
                        await self._papers.update_upload(session, upload_id, status="ready", error="")
                        job.status, job.error_code = "ready", None
                        from app.services.graph_sync import record_paper_change

                        await record_paper_change(session, paper_id)
                        return
                    job.stage = {"parse": "enrich", "enrich": "persist", "persist": "index"}[stage]
                    job.attempts, job.error_code = 1, None
                    if stage == "parse" and handoff:
                        job.status = "queued"
                        await schedule(session, "paper", upload_id)
                if stage == "parse" and handoff:
                    return
            finally:
                logger.info("ingestion_stage_finished upload_id=%s stage=%s attempt=%s duration_seconds=%.3f",
                            upload_id, stage, stage_attempt, time.monotonic() - stage_started)


ingestion_service = IngestionService()
