"""Deployment-wide parser quotas. PostgreSQL is authoritative; no local fallback."""
from __future__ import annotations

import asyncio
import logging
import errno
import shutil
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, and_, cast, delete, exists, func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import session_scope
from app.models.orm import Upload, utcnow
from app.models.parsing import ParseAdmission, ParseBatch, ParseLease
from app.models.task_dispatch import IngestionJob

logger = logging.getLogger(__name__)


class ParserLimits(BaseModel):
    model_config = ConfigDict(frozen=True)
    upload_bytes: int = Field(default=1024**3, gt=0)
    io_chunk_bytes: int = Field(default=1024**2, gt=0)
    uploads: int = Field(default=2, gt=0)
    unfinished: int = Field(default=4, gt=0)
    documents: int = Field(default=2, gt=0)
    cpu_processes: int = Field(default=2, gt=0)
    remote_batches: int = Field(default=4, gt=0)
    batches_per_document: int = Field(default=2, gt=0)
    batch_window: int = Field(default=4, gt=0)
    max_pages: int = Field(default=5000, gt=0)
    max_batches: int = Field(default=1024, gt=0)
    batch_pdf_bytes: int = Field(default=10_000_000, gt=0)
    batch_pdf_pages: int = Field(default=20, gt=0)
    batch_markdown_bytes: int = Field(default=4 * 1024**2, gt=0)
    markdown_bytes: int = Field(default=16 * 1024**2, gt=0)
    image_bytes: int = Field(default=32 * 1024**2, gt=0)
    images_bytes: int = Field(default=2 * 1024**3, gt=0)
    workspace_bytes: int = Field(default=8 * 1024**3, gt=0)
    total_workspace_bytes: int = Field(default=32 * 1024**3, gt=0)
    min_free_bytes: int = Field(default=8 * 1024**3, ge=0)
    pdf_timeout: float = Field(default=900, gt=0)
    pdf_rss_bytes: int = Field(default=1536 * 1024**2, gt=0)
    submit_per_minute: float = Field(default=6, gt=0)
    poll_per_second: float = Field(default=2, gt=0)
    batch_timeout: float = Field(default=900, gt=0)
    poll_interval: float = Field(default=3, ge=0)
    language: str = "ch"
    preprocess_strategy: str = "compress_then_split"
    ghostscript_timeout: float = Field(default=120, gt=0)
    ghostscript_executable: str = "gs"

    @classmethod
    def from_settings(cls):
        values = {name: getattr(settings, "parser_" + name) for name in cls.model_fields
                  if hasattr(settings, "parser_" + name)}
        values.update(upload_bytes=settings.max_upload_bytes, batch_pdf_bytes=settings.mineru_max_bytes,
                      batch_pdf_pages=settings.mineru_max_pages,
                      batch_timeout=settings.mineru_batch_timeout, poll_interval=settings.mineru_poll_interval,
                      language=settings.mineru_language, preprocess_strategy=settings.pdf_preprocess_strategy,
                      ghostscript_timeout=settings.ghostscript_timeout, ghostscript_executable=settings.ghostscript_executable)
        return cls(**values)


class ParserResourceError(RuntimeError):
    def __init__(self, code, status_code=429, retry_after=5):
        self.code, self.status_code, self.retry_after = code, status_code, retry_after
        if status_code == 429:
            logger.info("parser_capacity code=%s retry_after=%s", code, retry_after)
        super().__init__(code)


@dataclass
class LeaseHandle:
    token: str
    retained: bool = False

    def retain(self):
        self.retained = True


class ParserResources:
    @asynccontextmanager
    async def _db(self):
        try:
            async with session_scope() as session:
                yield session
        except SQLAlchemyError as exc:
            raise ParserResourceError("parser_capacity_unavailable", 503) from exc
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise ParserResourceError("parser_insufficient_storage", 507) from exc
            raise ParserResourceError("parser_capacity_unavailable", 503) from exc
        except TimeoutError as exc:
            raise ParserResourceError("parser_capacity_unavailable", 503) from exc

    async def _lock(self, session):
        await session.execute(text("SELECT pg_advisory_xact_lock(7319042201)"))

    async def admit(self, upload_id, user_id, limits=None, *, existing=False):
        limits = limits or ParserLimits.from_settings()
        try:
            async with self._db() as session:
                await self._lock(session)
                rows = list((await session.scalars(select(ParseAdmission).where(
                    ParseAdmission.status != "released"))).all())
                if any(row.upload_id == upload_id for row in rows):
                    raise ParserResourceError("duplicate_upload_admission", 409)
                if len(rows) >= limits.unfinished or (not existing and sum(r.status == "uploading" for r in rows) >= limits.uploads):
                    raise ParserResourceError("parser_capacity_exhausted")
                reserved = sum(row.reserved_bytes for row in rows)
                if reserved + limits.workspace_bytes > limits.total_workspace_bytes:
                    raise ParserResourceError("parser_storage_capacity_exhausted", 507)
                root = settings.upload_path
                root.mkdir(parents=True, exist_ok=True)
                outstanding = sum(max(0, row.reserved_bytes - row.used_bytes) for row in rows)
                if shutil.disk_usage(root).free < outstanding + limits.workspace_bytes + limits.min_free_bytes:
                    raise ParserResourceError("parser_insufficient_storage", 507)
                row = ParseAdmission(upload_id=upload_id, user_id=user_id, status="queued" if existing else "uploading",
                    limits=limits.model_dump(), reserved_bytes=limits.workspace_bytes,
                    expires_at=None if existing else utcnow() + timedelta(minutes=20))
                session.add(row)
                await session.flush()
                return row
        except ParserResourceError:
            raise
        except Exception as exc:
            raise ParserResourceError("parser_capacity_unavailable", 503) from exc

    async def adopt_existing(self, upload_id, user_id, limits=None):
        try:
            return await self.admit(upload_id, user_id, limits, existing=True)
        except ParserResourceError as exc:
            if exc.code != "duplicate_upload_admission":
                raise
            async with self._db() as session:
                return await session.get(ParseAdmission, upload_id)

    @asynccontextmanager
    async def upload_session(self, upload_id):
        """Keep admission alive during slow uploads, cancel on lost authority."""
        caller = asyncio.current_task()
        async def heartbeat():
            try:
                while True:
                    await asyncio.sleep(10)
                    async with self._db() as session:
                        result = await session.execute(update(ParseAdmission).where(
                            ParseAdmission.upload_id == upload_id, ParseAdmission.status == "uploading",
                            ParseAdmission.expires_at > utcnow()).values(
                                expires_at=utcnow() + timedelta(minutes=20), updated_at=utcnow()))
                        if result.rowcount != 1:
                            raise RuntimeError("upload admission lost")
            except asyncio.CancelledError:
                raise
            except Exception:
                caller.cancel()
        task = asyncio.create_task(heartbeat())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def reap_abandoned_uploads(self):
        """Fence abandoned uploads; caller removes their owned temp files before release."""
        async with self._db() as session:
            await self._lock(session)
            rows = list((await session.scalars(select(ParseAdmission).where(
                ParseAdmission.status == "uploading", ParseAdmission.expires_at < utcnow())
                .with_for_update())).all())
            for row in rows:
                row.status, row.expires_at = "abandoned", None
            return [row.upload_id for row in rows]

    def upload_lease(self, upload_id):
        return self.upload_session(upload_id)

    async def recover_uploads(self):
        identifiers = await self.reap_abandoned_uploads()
        async with self._db() as session:
            old = list((await session.scalars(select(ParseAdmission.upload_id).where(
                ParseAdmission.status == "abandoned"))).all())
        for identifier in set(identifiers + old):
            # IDs originate in UUID admissions, never from filesystem enumeration.
            from uuid import UUID
            if str(UUID(identifier)) != identifier:
                continue
            for suffix in (".pdf.part", ".pdf"):
                path = settings.upload_path / (identifier + suffix)
                await asyncio.to_thread(path.unlink, missing_ok=True)
            await self.release(identifier)
        return len(set(identifiers + old))

    async def mark_queued(self, upload_id, session=None):
        async def apply(db):
            result = await db.execute(update(ParseAdmission).where(ParseAdmission.upload_id == upload_id,
                ParseAdmission.status == "uploading").values(status="queued", expires_at=None, updated_at=utcnow()))
            if result.rowcount != 1:
                raise ParserResourceError("parser_upload_admission_lost", 503)
        if session is not None:
            await apply(session)
        else:
            async with self._db() as db:
                await apply(db)

    async def recover_terminal(self):
        """Compensate crashes between terminal ingestion commit and quota release."""
        unknown_codes = ("mineru_submission_unknown", "mineru_remote_unresolved")
        terminal_job = exists(select(IngestionJob.upload_id).where(
            IngestionJob.upload_id == ParseAdmission.upload_id,
            or_(IngestionJob.status == "ready", and_(IngestionJob.status == "failed",
                func.coalesce(IngestionJob.error_code, "").not_in(unknown_codes)))))
        unresolved = exists(select(ParseBatch.id).where(ParseBatch.upload_id == ParseAdmission.upload_id,
            or_(ParseBatch.state == "submission_unknown", and_(ParseBatch.task_id.is_not(None),
                ParseBatch.state != "done",
                func.coalesce(ParseBatch.payload["remote_state"].as_string(), "").not_in(("done", "failed"))))))
        # Deleting a queued paper cascades its Upload/Job rows. Its reservation
        # can be reclaimed only when no retained remote execution remains.
        deleted_upload = and_(
            ~exists(select(Upload.id).where(Upload.id == ParseAdmission.upload_id)),
            ~exists(select(IngestionJob.upload_id).where(IngestionJob.upload_id == ParseAdmission.upload_id)),
            ~exists(select(ParseLease.token).where(ParseLease.kind == "remote",
                ParseLease.owner.startswith(ParseAdmission.upload_id + ":"),
                or_(ParseLease.retained.is_(True), ParseLease.expires_at > utcnow()))))
        async with self._db() as session:
            await self._lock(session)
            # A crash after recording a remote terminal result can leave a retained
            # lease behind. Expiry alone is never evidence that remote work ended.
            terminal_batch = exists(select(ParseBatch.id).where(
                ParseLease.owner == (ParseBatch.upload_id + ":" + ParseBatch.revision + ":" + cast(ParseBatch.ordinal, String)),
                ParseBatch.state != "submission_unknown",
                or_(ParseBatch.state == "done", ParseBatch.payload["remote_state"].as_string().in_(("done", "failed")))))
            await session.execute(delete(ParseLease).where(ParseLease.kind == "remote",
                ParseLease.expires_at <= utcnow(), terminal_batch))
            result = await session.execute(update(ParseAdmission).where(
                ParseAdmission.status.not_in(("released", "held", "uploading", "abandoned")),
                or_(terminal_job, deleted_upload), ~unresolved).values(status="released", expires_at=None, updated_at=utcnow()))
            return result.rowcount

    async def adopt_remote_batch(self, owner):
        """Import existing remote work as a retained fact, even above current quota."""
        async with self._db() as session:
            await self._lock(session)
            present = await session.scalar(select(ParseLease.token).where(
                ParseLease.kind == "remote", ParseLease.owner == owner).limit(1))
            if present is None:
                session.add(ParseLease(token=str(uuid4()), kind="remote", owner=owner,
                    retained=True, expires_at=utcnow()))

    async def get_limits(self, upload_id):
        async with self._db() as session:
            row = await session.get(ParseAdmission, upload_id)
            if row is None:
                raise ParserResourceError("parser_admission_missing", 503)
            return ParserLimits.model_validate(row.limits)

    async def release(self, upload_id, keep_evidence=False):
        async with self._db() as session:
            await session.execute(update(ParseAdmission).where(ParseAdmission.upload_id == upload_id)
                .values(status="held" if keep_evidence else "released", expires_at=None, updated_at=utcnow()))

    async def set_usage(self, upload_id, used_bytes):
        async with self._db() as session:
            row = await session.get(ParseAdmission, upload_id, with_for_update=True)
            if row is None:
                raise ParserResourceError("parser_admission_missing", 503)
            if used_bytes > row.reserved_bytes:
                raise ParserResourceError("parser_workspace_exceeded", 507)
            row.used_bytes, row.updated_at = used_bytes, utcnow()

    @asynccontextmanager
    async def capacity(self, kind, owner, limits=None):
        limits = limits or ParserLimits.from_settings()
        maximum = {"upload": limits.uploads, "document": limits.documents,
                   "cpu": limits.cpu_processes, "remote": limits.remote_batches}[kind]
        handle = LeaseHandle(str(uuid4()))
        async with self._db() as session:
            await self._lock(session)
            now = utcnow()
            await session.execute(delete(ParseLease).where(ParseLease.kind == kind,
                ParseLease.expires_at < now, ParseLease.retained.is_(False)))
            rows = list((await session.scalars(select(ParseLease).where(ParseLease.kind == kind))).all())
            retained = next((r for r in rows if r.owner == owner and r.retained and r.expires_at <= now), None)
            if retained is not None:
                await session.delete(retained)
            elif len(rows) >= maximum:
                raise ParserResourceError("parser_" + kind + "_capacity_exhausted")
            session.add(ParseLease(token=handle.token, kind=kind, owner=owner,
                expires_at=now + timedelta(seconds=60), retained=kind == "remote"))
        task = asyncio.current_task()
        lost = False
        async def renew():
            nonlocal lost
            try:
                while True:
                    await asyncio.sleep(10)
                    async with self._db() as session:
                        result = await session.execute(update(ParseLease).where(ParseLease.token == handle.token)
                            .values(expires_at=utcnow() + timedelta(seconds=60)))
                        if result.rowcount != 1:
                            raise RuntimeError("parser lease lost")
            except asyncio.CancelledError:
                raise
            except Exception:
                lost = True
                task.cancel()
        heartbeat = asyncio.create_task(renew())
        try:
            yield handle
        except asyncio.CancelledError:
            if lost:
                raise ParserResourceError("parser_lease_lost", 503) from None
            raise
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            async with self._db() as session:
                if handle.retained:
                    await session.execute(update(ParseLease).where(ParseLease.token == handle.token)
                        .values(retained=True, expires_at=utcnow()))
                else:
                    await session.execute(delete(ParseLease).where(ParseLease.token == handle.token))

    async def rate_limit(self, kind, limits=None):
        from redis.asyncio import Redis
        from app.reliability.guards import BUCKET
        limits = limits or ParserLimits.from_settings()
        rate = limits.submit_per_minute / 60 if kind == "submit" else limits.poll_per_second
        client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        try:
            wait = await client.eval(BUCKET, 1, "paper:parser:rate:" + kind, rate, 1)
            if int(wait) > 0:
                raise ParserResourceError("mineru_rate_limited", 429, max(1, (int(wait) + 999) // 1000))
        except ParserResourceError:
            raise
        except Exception as exc:
            raise ParserResourceError("parser_rate_limiter_unavailable", 503) from exc
        finally:
            await client.aclose()


resources = ParserResources()
