"""Application-transaction memory job ledger (no Store or model side effects)."""
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select, or_, and_
from sqlalchemy.dialects.postgresql import insert
from app.models.orm import new_id, utcnow
from app.models.workspace import WorkspaceProject
from app.models.memory_updates import MemoryUpdateJob

MAX_ATTEMPTS = 5


async def require_project(session, user_id, project_id):
    project = await session.scalar(select(WorkspaceProject).where(
        WorkspaceProject.id == project_id, WorkspaceProject.user_id == user_id))
    if project is None:
        raise HTTPException(404, "Workspace project not found")
    return project


async def register_event(session, *, user_id, project_id, source_event_id, sources):
    await require_project(session, user_id, project_id)
    now = utcnow()
    await session.execute(insert(MemoryUpdateJob).values(id=new_id(), user_id=user_id,
        project_id=project_id, source_event_id=source_event_id, sources=sources,
        status="pending", attempts=0, step="project", next_attempt_at=now,
        created_at=now, updated_at=now).on_conflict_do_nothing(index_elements=["source_event_id"]))
    row = await session.scalar(select(MemoryUpdateJob).where(MemoryUpdateJob.source_event_id == source_event_id))
    if row.user_id != user_id or row.project_id != project_id:
        raise HTTPException(409, "Memory event ownership conflict")
    return row


async def claim_jobs(session, limit=10, *, user_id=None, project_id=None):
    now = utcnow()
    # A working claim is leased, so a killed worker becomes retryable.
    query = select(MemoryUpdateJob).where(or_(
        and_(MemoryUpdateJob.status.in_(["pending", "retry_pending"]), MemoryUpdateJob.next_attempt_at <= now),
        and_(MemoryUpdateJob.status == "working", MemoryUpdateJob.updated_at < now - timedelta(minutes=5)))
        )
    if user_id:
        query = query.where(MemoryUpdateJob.user_id == user_id)
    if project_id:
        query = query.where(MemoryUpdateJob.project_id == project_id)
    rows = list(await session.scalars(query.order_by(MemoryUpdateJob.created_at)
        .limit(max(1, min(limit, 100))).with_for_update(skip_locked=True)))
    claimed = []
    for row in rows:
        if row.attempts >= MAX_ATTEMPTS:
            row.status, row.error, row.updated_at = "failed", "Update worker lease expired too many times", now
            continue
        row.status = "working"
        row.attempts += 1
        row.updated_at = now
        claimed.append(row)
    return claimed


async def fail_job(session, job_id, error):
    row = await session.get(MemoryUpdateJob, job_id, with_for_update=True)
    if row is None or row.status == "applied":
        return
    row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "retry_pending"
    row.error = str(error)[:2000]
    row.updated_at = utcnow()
    row.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 30 * 2 ** min(row.attempts, 7)))
