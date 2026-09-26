"""Postgres-backed thread, message, and run persistence."""

from __future__ import annotations

from typing import Any

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.models import Message, Run, Thread, User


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
    ) -> Thread | None:
        return await session.get(Thread, thread_id)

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
    ) -> Message:
        message = Message(
            thread_id=thread_id,
            role=role,
            content=content,
            metadata_json=metadata or {},
        )
        session.add(message)
        thread = await session.get(Thread, thread_id)
        if thread is not None:
            thread.updated_at = message.created_at
        await session.flush()
        return message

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
    ) -> Run:
        run = Run(
            thread_id=thread_id,
            user_id=user_id,
            status="queued",
            mode=mode,
            input_json={"goal": goal},
            state_json={},
        )
        session.add(run)
        await session.flush()
        return run

    async def get_run(self, session: AsyncSession, run_id: str) -> Run | None:
        return await session.get(Run, run_id)

    async def update_run(
        self,
        session: AsyncSession,
        run_id: str,
        *,
        status: str | None = None,
        output: dict[str, Any] | None = None,
        state: dict[str, Any] | None = None,
        error: str | None = None,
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
        await session.flush()
        return run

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

