"""Postgres-backed thread, message, and run persistence."""

from __future__ import annotations

from typing import Any

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Message, Run, Thread, User, new_id, utcnow
from app.models.workspace import WorkspaceProject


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
        project_id: str | None = None,
    ) -> Thread:
        await self.ensure_user(session, user_id)
        await self.validate_project(session, project_id, user_id)
        thread = Thread(
            user_id=user_id,
            title=title[:300],
            metadata_json=metadata or {},
            project_id=project_id,
            graph_version="phase20-v1",
            next_run_sequence=1,
        )
        session.add(thread)
        await session.flush()
        return thread

    async def validate_project(self, session: AsyncSession, project_id: str | None, user_id: str) -> None:
        if project_id is None:
            return
        project = await session.get(WorkspaceProject, project_id)
        if project is None or project.user_id != user_id:
            raise ValueError("Project not found")

    async def get_thread_for_update(self, session: AsyncSession, thread_id: str) -> Thread | None:
        result = await session.execute(select(Thread).where(Thread.id == thread_id).with_for_update())
        return result.scalar_one_or_none()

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
        idempotency_key: str | None = None,
        input_scope: dict[str, Any] | None = None,
    ) -> Run:
        thread = await self.get_thread_for_update(session, thread_id)
        if thread is None or thread.user_id != user_id:
            raise ValueError("Thread not found")
        if thread.graph_version != "phase20-v1":
            raise ValueError("Legacy conversation requires maintenance cleanup")
        request_input = {**(input_scope or {}), "goal": goal}
        project_id = request_input.get("project_id") or thread.project_id
        if project_id:
            await self.validate_project(session, project_id, user_id)
            if thread.project_id and thread.project_id != project_id:
                raise ValueError("Conversation project cannot be changed")
            request_input["project_id"] = project_id
        if request_input.get("task_type") and not project_id:
            raise ValueError("Workspace tasks require a bound project")
        if idempotency_key:
            result = await session.execute(select(Run).where(
                Run.thread_id == thread_id, Run.idempotency_key == idempotency_key,
            ))
            existing = result.scalar_one_or_none()
            if existing is not None:
                if (existing.input_json != request_input or existing.mode != mode
                        or existing.kind != kind or existing.parent_run_id != parent_run_id):
                    raise ValueError("Idempotency key is already bound to a different request")
                return existing
        if project_id and thread.project_id is None:
            result = await session.execute(select(Run.id).where(Run.thread_id == thread_id).limit(1))
            if result.scalar_one_or_none() is not None:
                raise ValueError("Only an empty conversation can first bind a project")
            thread.project_id = project_id
        sequence = thread.next_run_sequence
        thread.next_run_sequence = sequence + 1
        thread.updated_at = utcnow()
        run = Run(
            thread_id=thread_id,
            user_id=user_id,
            status="queued",
            mode=mode,
            kind=kind,
            delivery_status="pending",
            parent_run_id=parent_run_id,
            input_json=request_input,
            state_json={},
            queue_sequence=sequence,
            idempotency_key=idempotency_key,
            user_message_id=new_id(),
        )
        session.add(run)
        await session.flush()
        return run

    async def next_queued_run(self, session: AsyncSession, thread_id: str) -> Run | None:
        result = await session.execute(select(Run).where(
            Run.thread_id == thread_id, Run.status == "queued",
        ).order_by(Run.queue_sequence.asc()).limit(1))
        return result.scalar_one_or_none()

    async def claim_run(self, session: AsyncSession, run_id: str) -> bool:
        run = await self.get_run(session, run_id)
        if run is None:
            return False
        thread = await self.get_thread_for_update(session, run.thread_id)
        if thread is None or thread.graph_version != "phase20-v1":
            return False
        # The durable active identity survives approval/information interrupts.
        if thread.active_run_id:
            return thread.active_run_id == run.id and run.status in {"queued", "running"}
        if run.status != "queued":
            return False
        blocker = await session.execute(select(Run.id).where(
            Run.thread_id == thread.id,
            ((Run.status.in_(("running", "waiting_for_approval", "waiting_for_input")))
             | ((Run.status == "completed") & (Run.delivery_status != "delivered"))),
        ).limit(1))
        if blocker.scalar_one_or_none() is not None:
            return False
        first = await self.next_queued_run(session, thread.id)
        if first is None or first.id != run.id:
            return False
        thread.active_run_id = run.id
        await session.flush()
        return True

    async def release_run(self, session: AsyncSession, run_id: str) -> None:
        run = await self.get_run(session, run_id)
        if run is None:
            return
        thread = await self.get_thread_for_update(session, run.thread_id)
        if thread is not None and thread.active_run_id == run_id:
            thread.active_run_id = None
            await session.flush()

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
        checkpoint_id: str | None = None,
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
        if checkpoint_id is not None:
            run.checkpoint_id = checkpoint_id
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

