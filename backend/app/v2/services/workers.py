"""Background workers for ingestion and agent runs."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from app.config import settings
from app.v2.agent.service import agent_service
from app.v2.services.ingestion import ingestion_service
from app.v2.services.redis_streams import consume

logger = logging.getLogger(__name__)


class WorkerSupervisor:
    def __init__(self) -> None:
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        if not settings.v2_enable_workers or self.tasks:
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
                name="v2-ingestion-worker",
            ),
            asyncio.create_task(
                consume(
                    stream=settings.agent_run_stream,
                    group=settings.agent_run_consumer_group,
                    consumer="agent-1",
                    handler=self._handle_agent_run,
                    stop_event=self.stop_event,
                ),
                name="v2-agent-worker",
            ),
            asyncio.create_task(
                self._delivery_loop(),
                name="v2-agent-delivery-worker",
            ),
        ]
        logger.info("v2 background workers started")

    async def _handle_agent_run(self, payload: dict) -> None:
        await agent_service.initialize()
        if agent_service.run_manager is None:
            raise RuntimeError("agent service is not initialized")
        await agent_service.run_manager.execute(str(payload["run_id"]))

    async def _delivery_loop(self) -> None:
        """Retry completed runs whose parent thread was temporarily busy."""
        while not self.stop_event.is_set():
            try:
                if agent_service.run_manager is not None:
                    await agent_service.run_manager.deliver_pending()
                    await agent_service.run_manager.cleanup_expired_artifacts()
            except Exception:
                logger.exception("agent delivery loop failed")
            await asyncio.sleep(max(0.5, settings.agent_delivery_poll_seconds))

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
        logger.info("v2 background workers stopped")


worker_supervisor = WorkerSupervisor()

