"""Postgres-backed thread, message, and run persistence."""

from __future__ import annotations

from typing import Any

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import Message, Run, Thread, User, Paper, new_id, utcnow
from app.models.workspace import WorkspaceProject, WorkspaceMaterial, WorkspaceDraftRevision
from app.agent.state.definitions import GRAPH_VERSION, RUN_TERMINAL_STATUSES, RunEvent
from app.agent.state.lifecycle import initialize_run, transition_run, lock_run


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
            metadata_json={**(metadata or {}), "title_manually_set": title != "Untitled thread"},
            project_id=project_id,
            graph_version=GRAPH_VERSION,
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
        result = await session.execute(select(Thread).where(Thread.id == thread_id,
            Thread.metadata_json["deleted_at"].astext.is_(None)).with_for_update().execution_options(populate_existing=True))
        return result.scalar_one_or_none()

    async def get_thread(
        self,
        session: AsyncSession,
        thread_id: str,
        *,
        user_id: str | None = None,
    ) -> Thread | None:
        thread = await session.get(Thread, thread_id)
        if thread is None or (getattr(thread, "metadata_json", None) or {}).get("deleted_at"):
            return None
        if user_id is not None and thread.user_id != user_id:
            return None
        return thread

    async def list_threads(
        self,
        session: AsyncSession,
        *,
        user_id: str = "default_user",
        archived: bool = False,
    ) -> list[Thread]:
        result = await session.execute(
            select(Thread)
            .where(Thread.user_id == user_id, Thread.metadata_json["deleted_at"].astext.is_(None),
                   Thread.archived_at.is_not(None) if archived else Thread.archived_at.is_(None))
            .order_by(Thread.updated_at.desc())
        )
        return list(result.scalars().all())

    async def update_thread(self, session: AsyncSession, thread_id: str, *, user_id: str,
                            title: str | None = None, archived: bool | None = None) -> Thread:
        thread = await self.get_thread_for_update(session, thread_id)
        if thread is None or thread.user_id != user_id:
            raise ValueError("Thread not found")
        if archived:
            runs = await self.list_runs(session, thread_id)
            if thread.active_run_id or any(run.status not in RUN_TERMINAL_STATUSES
                    or (run.status == "completed" and run.delivery_status != "delivered") for run in runs):
                raise ValueError("Conversation has active, queued or undelivered runs")
        if title is not None:
            if not title.strip():
                raise ValueError("Title cannot be blank")
            thread.title = title.strip()[:300]
            thread.metadata_json = {**thread.metadata_json, "title_manually_set": True}
        if archived is not None:
            thread.archived_at = utcnow() if archived else None
        thread.updated_at = utcnow()
        await session.flush()
        return thread

    async def delete_thread(self, session: AsyncSession, thread_id: str, *, user_id: str) -> None:
        thread = await self.get_thread_for_update(session, thread_id)
        if thread is None or thread.user_id != user_id:
            raise ValueError("Thread not found")
        if thread.archived_at is None:
            raise ValueError("仅已归档会话可以删除")
        runs = await self.list_runs(session, thread_id)
        if thread.active_run_id or any(run.status not in RUN_TERMINAL_STATUSES
                or (run.status == "completed" and run.delivery_status != "delivered") for run in runs):
            raise ValueError("会话仍有未结束或未交付的任务，暂时无法删除")
        # A tombstone hides all conversation APIs without cascading through Runs
        # and deleting project compilation receipts, PDFs or workspace records.
        now = utcnow()
        thread.metadata_json = {**thread.metadata_json, "deleted_at": now.isoformat()}
        from app.config import settings
        if settings.context_management_enabled:
            from app.agent.context.history import queue_thread_deletion
            await queue_thread_deletion(session, user_id, thread_id)
        thread.updated_at = now
        await session.flush()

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
        # A project also serializes draft initialization. Keep project -> thread
        # lock order consistent with deterministic compilation admission.
        observed = await self.get_thread(session, thread_id, user_id=user_id)
        if observed is None:
            raise ValueError("Thread not found")
        locked_project_id = (input_scope or {}).get("project_id") or observed.project_id
        project_id = locked_project_id
        project = None
        if project_id:
            project = await session.scalar(select(WorkspaceProject).where(
                WorkspaceProject.id == project_id, WorkspaceProject.user_id == user_id).with_for_update())
            if project is None:
                raise ValueError("Project not found")
        thread = await self.get_thread_for_update(session, thread_id)
        if thread is None or thread.user_id != user_id:
            raise ValueError("Thread not found")
        if thread.archived_at is not None:
            raise ValueError("Archived conversation is read-only")
        if thread.graph_version != GRAPH_VERSION:
            raise ValueError("Legacy conversation requires maintenance cleanup")
        request_input = {**(input_scope or {}), "goal": goal}
        request_input.pop("research_graph_generation", None)
        request_input.pop("crosspaper_strategy", None)
        project_id = request_input.get("project_id") or thread.project_id
        if project_id != locked_project_id:
            raise ValueError("Conversation project binding changed; retry admission")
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
                # An omitted revision means the revision chosen on the original
                # admission, even when the user has saved a newer draft since.
                if request_input.get("draft_revision") is None and "draft_revision" in existing.input_json:
                    request_input["draft_revision"] = existing.input_json["draft_revision"]
                if "draft_revision" in existing.input_json:
                    request_input["draft_base_version_id"] = existing.input_json.get("draft_base_version_id")
                if "workspace_skill_versions" in existing.input_json:
                    request_input["workspace_skill_versions"] = existing.input_json["workspace_skill_versions"]
                if "execution_policy" in existing.input_json:
                    request_input["execution_policy"] = existing.input_json["execution_policy"]
                if "intent_router" in existing.input_json:
                    request_input["intent_router"] = existing.input_json["intent_router"]
                if "research_graph_generation" in existing.input_json:
                    request_input["research_graph_generation"] = existing.input_json["research_graph_generation"]
                if "crosspaper_strategy" in existing.input_json:
                    request_input["crosspaper_strategy"] = existing.input_json["crosspaper_strategy"]
                if (existing.input_json != request_input or existing.mode != mode
                        or existing.kind != kind or existing.parent_run_id != parent_run_id):
                    raise ValueError("Idempotency key is already bound to a different request")
                return existing
        from app.config import settings
        if "research_options" in request_input and kind not in {"compile", "context"}:
            from app.services.crosspaper_evidence import LEGACY_STRATEGY, OPTIMIZED_STRATEGY

            request_input["crosspaper_strategy"] = (
                OPTIMIZED_STRATEGY if settings.crosspaper_evidence_enabled
                and settings.crosspaper_latency_optimization_enabled else LEGACY_STRATEGY
            )
        if settings.graph_projection_enabled and kind not in {"compile", "context"}:
            from app.services.graph_generation import active_generation

            request_input["research_graph_generation"] = await active_generation(session)
        if settings.model_budget_enabled and not request_input.get("execution_policy") and kind != "compile":
            from app.agent.budget.capabilities import snapshot
            request_input["execution_policy"] = await snapshot(request_input.get("budget"))
        request_input["intent_router"] = {
            "mode": settings.intent_router_mode if kind not in {"compile", "context"} and not parent_run_id else "off",
            "model": settings.intent_router_model or settings.chat_model,
            "timeout_seconds": settings.intent_router_timeout_seconds,
            "input_char_budget": settings.intent_router_input_char_budget,
        }
        if project_id and thread.project_id is None:
            result = await session.execute(select(Run.id).where(Run.thread_id == thread_id).limit(1))
            if result.scalar_one_or_none() is not None:
                raise ValueError("Only an empty conversation can first bind a project")
            thread.project_id = project_id
        if kind == "context" and thread.active_run_id:
            active = await session.get(Run, thread.active_run_id)
            if active and active.status == "waiting_for_input" and (active.state_json or {}).get("interrupt", {}).get("type") == "context_recovery":
                raise ValueError("Resume context recovery on the active Run instead of queueing a compaction")
        if project_id and kind != "context":
            from app.workspaces.drafts import draft_service
            revision = request_input.get("draft_revision")
            if revision is None:
                _, draft = await draft_service._current(session, project)
            else:
                if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                    raise ValueError("Invalid draft revision")
                draft = await session.scalar(select(WorkspaceDraftRevision).where(
                    WorkspaceDraftRevision.project_id == project_id,
                    WorkspaceDraftRevision.revision == revision))
                if draft is None:
                    raise ValueError("Draft revision does not belong to project")
            request_input["draft_revision"] = draft.revision
            request_input["draft_base_version_id"] = draft.base_version_id
            if request_input.get("task_type"):
                from app.workspaces.admission import skill_snapshot
                request_input["workspace_skill_versions"] = await skill_snapshot(session, user_id, project_id)
        elif request_input.get("draft_revision") is not None:
            raise ValueError("Draft revision requires a bound project")
        options = request_input.get("research_options") or {}
        papers = set(options.get("selected_paper_ids", []))
        if papers:
            found_papers = set(await session.scalars(select(Paper.paper_id).where(Paper.paper_id.in_(papers))))
            if found_papers != papers:
                raise ValueError("Selected paper not found")
        materials = set(options.get("selected_material_ids", []))
        if materials:
            found = set(await session.scalars(select(WorkspaceMaterial.id).where(
                WorkspaceMaterial.project_id == project_id, WorkspaceMaterial.id.in_(materials))))
            if found != materials:
                raise ValueError("Selected project material not found")
        sequence = thread.next_run_sequence
        if kind != "context" and sequence == 1 and not (thread.metadata_json or {}).get("title_manually_set"):
            thread.title = (goal.splitlines()[0].strip() or "研究对话")[:30]
        thread.next_run_sequence = sequence + 1
        thread.updated_at = utcnow()
        run = Run(
            thread_id=thread_id,
            user_id=user_id,
            lifecycle_revision=0,
            mode=mode,
            kind=kind,
            delivery_status="pending",
            parent_run_id=parent_run_id,
            input_json=request_input,
            state_json={},
            queue_sequence=sequence,
            idempotency_key=idempotency_key,
            user_message_id=None if kind == "context" else new_id(),
        )
        session.add(run)
        await initialize_run(session, thread, run)
        if request_input.get("execution_policy") and not request_input["execution_policy"].get("root_run_id"):
            request_input = {**request_input, "execution_policy": {**request_input["execution_policy"], "root_run_id": run.id}}
            run.input_json = request_input
        if project_id and not parent_run_id and kind != "context":
            from app.agent.memory.pipeline import register_source_event
            await register_source_event(session, user_id=user_id, project_id=project_id,
                source_event_id=f"run:{run.id}:user", source_data={
                    "kind": "user_run", "source_id": run.id})
        if kind != "sync":
            from app.services.task_dispatch import schedule
            await schedule(session, "run", run.id)
        return run

    async def next_queued_run(self, session: AsyncSession, thread_id: str) -> Run | None:
        result = await session.execute(select(Run).where(
            Run.thread_id == thread_id, Run.status == "queued",
        ).order_by(Run.queue_sequence.asc()).limit(1))
        return result.scalar_one_or_none()

    async def claim_run(self, session: AsyncSession, run_id: str, *, observer=None) -> bool:
        from app.agent.state.definitions import RunAdmissionUnavailable
        run = await self.get_run(session, run_id)
        if run is None:
            return False
        try:
            await transition_run(session, run_id,
                RunEvent.CONTINUE if run.status == "running" else RunEvent.CLAIM,
                observer=observer)
        except RunAdmissionUnavailable:
            return False
        return True

    async def transition_run(self, session: AsyncSession, run_id: str, event: RunEvent | str,
                             **kwargs) -> Run:
        return await transition_run(session, run_id, event, **kwargs)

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
        try:
            _, run = await lock_run(session, run_id)
            return run
        except ValueError:
            return None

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
            .join(Thread, Thread.id == Run.thread_id)
            .where(
                Thread.graph_version == GRAPH_VERSION,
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

