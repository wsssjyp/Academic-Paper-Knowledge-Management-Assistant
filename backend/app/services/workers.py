"""Background workers for ingestion and agent runs."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from app.config import settings
from app.agent.service import agent_service
from app.services.ingestion import ingestion_service
from app.services.redis_streams import consume

logger = logging.getLogger(__name__)


class WorkerSupervisor:
    def __init__(self) -> None:
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.run_tasks: dict[str, asyncio.Task] = {}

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
            asyncio.create_task(
                consume(
                    stream=settings.paper_ingestion_stream,
                    group="paper-ingestion",
                    consumer="ingestion-1",
                    handler=ingestion_service.handle_stream_payload,
                    stop_event=self.stop_event,
                ),
                name="ingestion-worker",
            ),
            asyncio.create_task(
                consume(
                    stream=settings.agent_run_stream,
                    group=settings.agent_run_consumer_group,
                    consumer="agent-1",
                    handler=self._handle_agent_run,
                    stop_event=self.stop_event,
                ),
                name="agent-worker",
            ),
            asyncio.create_task(
                self._delivery_loop(),
                name="agent-delivery-worker",
            ),
            asyncio.create_task(self._memory_loop(), name="memory-update-worker"),
            asyncio.create_task(self._subtask_loop(), name="subtask-worker"),
        ]
        logger.info("background workers started")

    async def _handle_agent_run(self, payload: dict) -> None:
        await agent_service.initialize()
        if agent_service.run_manager is None:
            raise RuntimeError("agent service is not initialized")
        run_id = str(payload["run_id"])
        if run_id in self.run_tasks or len(self.run_tasks) >= 8:
            return  # SQL queue will dispatch again; no request is lost.
        async def execute():
            try:
                await agent_service.run_manager.execute(run_id)
            except Exception:
                logger.exception("agent run failed: %s", run_id)
            finally:
                self.run_tasks.pop(run_id, None)
        self.run_tasks[run_id] = asyncio.create_task(execute(), name=f"queued-run-{run_id}")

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
                        Run.status == "completed", Run.input_json["project_id"].astext.is_not(None),
                        ~select(MemoryUpdateJob.id).where(
                            MemoryUpdateJob.source_event_id == ("run:" + Run.id + ":completed")
                        ).exists()).limit(20))).scalars().all())
                for run in candidates:
                    await notes_service.reconcile_run(run.id, run.user_id, run.input_json["project_id"], run.output_json or {})
                await notes_service.process_pending(limit=10)
            except Exception:
                logger.exception("memory update/reconciliation loop failed")
            await asyncio.sleep(max(1.0, settings.agent_delivery_poll_seconds))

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
        for task in self.run_tasks.values():
            task.cancel()
        for task in list(self.run_tasks.values()):
            with suppress(asyncio.CancelledError):
                await task
        self.run_tasks = {}
        if not self.tasks:
            return
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with suppress(asyncio.CancelledError):
                await task
        self.tasks = []
        logger.info("background workers stopped")


worker_supervisor = WorkerSupervisor()

