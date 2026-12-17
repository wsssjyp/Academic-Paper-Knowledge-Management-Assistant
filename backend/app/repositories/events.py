"""Append-only event log for runs."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Event, Run
from app.services.run_event_wakeups import wake_run_after_commit


class EventRepository:
    """Persist and paginate run events with a stable per-run sequence."""

    async def append(
        self,
        session: AsyncSession,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        event_key: str | None = None,
        parent_id: str | None = None,
        status: str | None = None,
    ) -> Event:
        run = await session.get(Run, run_id, with_for_update=True)
        if run is None:
            raise ValueError(f"run not found: {run_id}")
        current = await session.scalar(
            select(func.max(Event.seq)).where(Event.run_id == run_id)
        )
        event = Event(
            run_id=run_id,
            seq=int(current or 0) + 1,
            type=event_type,
            event_key=event_key,
            parent_id=parent_id,
            status=status,
            payload=payload or {},
        )
        session.add(event)
        await session.flush()
        wake_run_after_commit(session, run_id)
        return event

    async def list_after(
        self,
        session: AsyncSession,
        run_id: str,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> list[Event]:
        result = await session.execute(
            select(Event)
            .where(Event.run_id == run_id, Event.seq > after_seq)
            .order_by(Event.seq.asc())
            .limit(limit)
        )
        return list(result.scalars().all())


event_repository = EventRepository()

