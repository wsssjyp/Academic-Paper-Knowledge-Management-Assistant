"""Postgres-backed thread, message, and run persistence."""

from __future__ import annotations

from typing import Any

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Message, Run, Thread, User


class ConversationRepository:
    """Operations for threads and their messages."""

    async def ensure_user(
        self,
        session: AsyncSession,
        user_id: str = "default_user",
    ) -> User:
        user = await session.get(User, user_id)
        if user is None:
            user = User(id=user_id, display_name="Default User")
            session.add(user)
            await session.flush()
        return user

    async def create_thread(
        self,
        session: AsyncSession,
        *,
        user_id: str = "default_user",
        title: str = "Untitled thread",
        metadata: dict[str, Any] | None = None,
    ) -> Thread:
        await self.ensure_user(session, user_id)
        thread = Thread(
            user_id=user_id,
            title=title[:300],
            metadata_json=metadata or {},
        )
        session.add(thread)
        await session.flush()
        return thread

    async def get_thread(
        self,
        session: AsyncSession,
        thread_id: str,
        *,
        user_id: str | None = None,
    ) -> Thread | None:
        thread = await session.get(Thread, thread_id)
        if thread is None:
            return None
        if user_id is not None and thread.user_id != user_id:
            return None
        return thread

    async def list_threads(
        self,
        session: AsyncSession,
        *,
        user_id: str = "default_user",
    ) -> list[Thread]:
        result = await session.execute(
            select(Thread)
            .where(Thread.user_id == user_id)
            .order_by(Thread.updated_at.desc())
        )
        return list(result.scalars().all())

    async def add_message(
        self,
        session: AsyncSession,
        *,
        thread_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        message_id: str | None = None,
    ) -> Message:
        message = Message(id=message_id) if message_id else Message()
        message.thread_id = thread_id
        message.role = role
        message.content = content
        message.metadata_json = metadata or {}
        session.add(message)
        thread = await session.get(Thread, thread_id)
        if thread is not None:
            thread.updated_at = message.created_at
        await session.flush()
        return message

    async def get_message(
        self,
        session: AsyncSession,
        message_id: str,
    ) -> Message | None:
        return await session.get(Message, message_id)

    async def list_messages(
        self,
        session: AsyncSession,
        thread_id: str,
        *,
        limit: int = 100,
    ) -> list[Message]:
        result = await session.execute(
            select(Message)
            .where(Message.thread_id == thread_id)
            .order_by(Message.created_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def create_run(
        self,
        session: AsyncSession,
        *,
        thread_id: str,
        user_id: str = "default_user",
        goal: str,
        mode: str = "normal",
        kind: str = "async",
        parent_run_id: str | None = None,
    ) -> Run:
        run = Run(
            thread_id=thread_id,
            user_id=user_id,
            status="queued",
            mode=mode,
            kind=kind,
            delivery_status="pending",
            parent_run_id=parent_run_id,
            input_json={"goal": goal},
            state_json={},
        )
        session.add(run)
        await session.flush()
        return run

    async def get_run(self, session: AsyncSession, run_id: str) -> Run | None:
        return await session.get(Run, run_id)

    async def get_run_for_update(
        self,
        session: AsyncSession,
        run_id: str,
    ) -> Run | None:
        result = await session.execute(
            select(Run).where(Run.id == run_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_run_for_user(
        self,
        session: AsyncSession,
        run_id: str,
        user_id: str,
    ) -> Run | None:
        result = await session.execute(
            select(Run).where(Run.id == run_id, Run.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def update_run(
        self,
        session: AsyncSession,
        run_id: str,
        *,
        status: str | None = None,
        output: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        error: str | None = None,
        delivery_status: str | None = None,
        artifact_id: str | None = None,
        done_at: datetime | None = None,
        delivered_at: datetime | None = None,
    ) -> Run | None:
        run = await session.get(Run, run_id)
        if run is None:
            return None
        if status is not None:
            run.status = status
        if output is not None:
            run.output_json = output
        if state is not None:
            run.state_json = state
        if error is not None:
            run.error = error[:4000]
        if delivery_status is not None:
            run.delivery_status = delivery_status
        if artifact_id is not None:
            run.artifact_id = artifact_id
        if done_at is not None:
            run.done_at = done_at
        if delivered_at is not None:
            run.delivered_at = delivered_at
        await session.flush()
        return run

    async def list_undelivered_runs(
        self,
        session: AsyncSession,
        *,
        limit: int = 100,
    ) -> list[Run]:
        result = await session.execute(
            select(Run)
            .where(
                Run.status == "completed",
                Run.delivery_status != "delivered",
            )
            .order_by(Run.done_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_runs(
        self,
        session: AsyncSession,
        thread_id: str,
    ) -> list[Run]:
        result = await session.execute(
            select(Run)
            .where(Run.thread_id == thread_id)
            .order_by(Run.created_at.desc())
        )
        return list(result.scalars().all())

    async def list_stale_runs(
        self,
        session: AsyncSession,
        *,
        statuses: tuple[str, ...] = ("queued", "running"),
        older_than_seconds: int = 3600,
        limit: int = 100,
    ) -> list[Run]:
        cutoff = datetime.now(timezone.utc) - timedelta(
            seconds=max(0, older_than_seconds)
        )
        result = await session.execute(
            select(Run)
            .where(Run.status.in_(statuses), Run.updated_at < cutoff)
            .order_by(Run.updated_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())


conversation_repository = ConversationRepository()

