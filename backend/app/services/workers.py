"""Background workers for ingestion and agent runs."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from app.config import settings
from app.agent.service import agent_service
from app.services.task_dispatch import RUN_KINDS, RUN_ROUTES, broker, consume, consume_unrouted, publish_due

logger = logging.getLogger(__name__)


class WorkerSupervisor:
    def __init__(self) -> None:
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        if not settings.enable_workers or self.tasks:
            return
        try:
            await agent_service.initialize()
            if agent_service.run_manager is not None:
                summary = await agent_service.run_manager.reconcile_stale_runs()
                if summary["reconciled"] or summary["requeued"]:
                    logger.warning(
                        "reconciled stale runs: %s",
                        summary,
                    )
        except Exception:
            logger.exception("failed to reconcile stale runs during startup")
        self.stop_event = asyncio.Event()
        self.tasks = [
            *[asyncio.create_task(consume("run", self._handle_agent_dispatch,
                stop_event=self.stop_event,
                route=route), name=f"agent-worker-{index}")
                for index, route in enumerate(RUN_ROUTES)],
            asyncio.create_task(consume_unrouted(self.stop_event), name="task-quarantine-worker"),
            asyncio.create_task(self._dispatch_loop(), name="task-dispatch-worker"),
            asyncio.create_task(
                self._delivery_loop(),
                name="agent-delivery-worker",
            ),
            asyncio.create_task(self._memory_loop(), name="memory-update-worker"),
            asyncio.create_task(self._structured_memory_loop(), name="structured-memory-worker"),
            asyncio.create_task(self._memory_index_loop(), name="memory-index-worker"),
            asyncio.create_task(self._memory_maintenance_loop(), name="memory-maintenance-worker"),
            asyncio.create_task(self._subtask_loop(), name="subtask-worker"),
            *([asyncio.create_task(self._context_index_loop(), name="context-history-index-worker")]
                if settings.context_management_enabled else []),
        ]
        logger.info("background workers started")

    async def _handle_agent_dispatch(self, dispatch_id, acknowledge=None, *, expected_route=None):
        await agent_service.initialize()
        if agent_service.run_manager is None:
            raise RuntimeError("agent service is not initialized")
        await agent_service.run_manager.execute_dispatch(dispatch_id, acknowledge, expected_route=expected_route)

    async def _dispatch_loop(self):
        from app.services.task_queue_health import emit_snapshot
        next_snapshot = 0.0
        while not self.stop_event.is_set():
            try:
                await publish_due(kinds=RUN_KINDS)
                if asyncio.get_running_loop().time() >= next_snapshot:
                    await emit_snapshot(kinds=RUN_KINDS)
                    next_snapshot = asyncio.get_running_loop().time() + 30
            except Exception:
                logger.exception("task dispatch reconciliation failed")
            await asyncio.sleep(2)

    async def _delivery_loop(self) -> None:
        """Retry completed runs whose parent thread was temporarily busy."""
        while not self.stop_event.is_set():
            try:
                if agent_service.run_manager is None:
                    await agent_service.initialize()
                if agent_service.run_manager is not None:
                    await agent_service.run_manager.reconcile_stale_runs(older_than_seconds=5)
                    await agent_service.run_manager.terminate_pending()
                    await agent_service.run_manager.deliver_pending()
                    await agent_service.run_manager.dispatch_queued()
                    await agent_service.run_manager.cleanup_expired_artifacts()
            except Exception:
                logger.exception("agent delivery loop failed")
            await asyncio.sleep(max(0.5, settings.agent_delivery_poll_seconds))

    async def _memory_loop(self) -> None:
        """Note retries never depend on MCP availability or writing execution."""
        from sqlalchemy import select
        from app.agent.resources import agent_resources
        from app.agent.memory.updates import notes_service
        from app.db import session_scope
        from app.models.orm import Run
        from app.models.memory_updates import MemoryUpdateJob
        while not self.stop_event.is_set():
            try:
                await agent_resources.initialize()
                notes_service.bind_store(agent_resources.store)
                async with session_scope() as session:
                    candidates = list((await session.execute(select(Run).where(
                        Run.status == "completed", Run.kind != "context", Run.input_json["project_id"].astext.is_not(None),
                        ~select(MemoryUpdateJob.id).where(
                            MemoryUpdateJob.source_event_id == ("run:" + Run.id + ":completed")
                        ).exists()).order_by(Run.created_at, Run.id).limit(20))).scalars().all())
                for run in candidates:
                    await notes_service.reconcile_run(run.id, run.user_id, run.input_json["project_id"], run.output_json or {})
                await notes_service.process_pending(limit=10)
            except Exception:
                logger.exception("memory update/reconciliation loop failed")
            await asyncio.sleep(max(1.0, settings.agent_delivery_poll_seconds))

    async def _structured_memory_loop(self) -> None:
        from app.agent.memory.pipeline import process_source_jobs, register_source_event
        from app.models.structured_memory import MemorySourceJob, MemoryProjectMode
        from app.models.orm import Run
        from app.db import session_scope
        from sqlalchemy import select
        while not self.stop_event.is_set():
            try:
                # Bounded recovery for messages admitted before this migration.
                # Includes failed/cancelled Runs: their actual user input exists.
                async with session_scope() as session:
                    rows = list(await session.scalars(select(Run).join(MemoryProjectMode,
                        MemoryProjectMode.project_id == Run.input_json["project_id"].astext).where(
                        MemoryProjectMode.user_id == Run.user_id,
                        MemoryProjectMode.mode.in_(["shadow", "on"]), Run.parent_run_id.is_(None), Run.kind != "context",
                        ~select(MemorySourceJob.id).where(MemorySourceJob.user_id == Run.user_id,
                            MemorySourceJob.source_event_id == ("run:" + Run.id + ":user")).exists()
                    ).order_by(Run.created_at, Run.id).limit(20)))
                    for run in rows:
                        await register_source_event(session, user_id=run.user_id,
                            project_id=run.input_json["project_id"], source_event_id=f"run:{run.id}:user",
                            source_data={"kind": "user_run", "source_id": run.id})
                await process_source_jobs(limit=10)
            except Exception:
                logger.exception("structured memory extraction loop failed")
            await asyncio.sleep(max(1.0, settings.agent_delivery_poll_seconds))

    async def _memory_index_loop(self) -> None:
        from app.agent.memory.index import process_index_jobs
        while not self.stop_event.is_set():
            try:
                await process_index_jobs(limit=10)
            except Exception:
                logger.exception("memory indexing loop failed")
            await asyncio.sleep(max(1.0, settings.agent_delivery_poll_seconds))

    async def _context_index_loop(self) -> None:
        from app.agent.context.history import history_service
        while not self.stop_event.is_set():
            try:
                await history_service.process_index_jobs(limit=10)
            except Exception:
                logger.exception("context history index work remains pending")
            await asyncio.sleep(max(1.0, settings.agent_delivery_poll_seconds))

    async def _memory_maintenance_loop(self) -> None:
        from app.agent.memory.maintenance import process_maintenance
        while not self.stop_event.is_set():
            try:
                await process_maintenance(limit=5)
            except Exception:
                logger.exception("memory housekeeping loop failed")
            await asyncio.sleep(60)

    async def _subtask_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                if agent_service.subtask_scheduler is not None:
                    await agent_service.subtask_scheduler.tick()
            except Exception:
                logger.exception("durable subtask dispatch failed")
            await asyncio.sleep(1)

    async def stop(self) -> None:
        self.stop_event.set()
        if not self.tasks:
            return
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with suppress(asyncio.CancelledError):
                await task
        self.tasks = []
        await broker.close()
        logger.info("background workers stopped")


worker_supervisor = WorkerSupervisor()

