"""Standalone paper workers; no Agent runtime is initialized in this process."""
from __future__ import annotations

import asyncio
import logging
import signal
import time

from app.config import settings
from app.db import close_db
from app.services.ingestion import ingestion_service
from app.services.task_dispatch import GRAPH, PAPER, PAPER_KINDS, PAPER_PARSE, broker, consume, publish_due

logger = logging.getLogger(__name__)


async def run():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(name, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    (settings.upload_path / ".tmp").mkdir(exist_ok=True)
    kinds = (*PAPER_KINDS, GRAPH.kind) if settings.graph_projection_enabled else PAPER_KINDS

    async def reconcile():
        snapshot_at = 0.0
        while not stop.is_set():
            try:
                from app.services.parser_resources import resources
                await resources.recover_uploads()
                await resources.recover_terminal()
                await publish_due(kinds=kinds)
                await ingestion_service.recover_pending()
                if time.monotonic() - snapshot_at >= 30:
                    from app.services.parser_observability import emit_snapshot
                    await emit_snapshot()
                    from app.services.task_queue_health import emit_snapshot as emit_queue_snapshot
                    await emit_queue_snapshot(kinds=kinds)
                    snapshot_at = time.monotonic()
            except Exception:
                logger.exception("paper dispatch reconciliation failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except TimeoutError:
                pass

    tasks = [asyncio.create_task(reconcile(), name="paper-outbox")]
    tasks.append(asyncio.create_task(consume("paper_parse", ingestion_service.handle_parse_dispatch,
        stop_event=stop, route=PAPER_PARSE), name="paper-parse"))
    tasks.append(asyncio.create_task(consume("paper", ingestion_service.handle_dispatch,
        stop_event=stop, route=PAPER), name="paper-ingest"))
    if settings.graph_projection_enabled:
        from app.services.graph_sync import handle_projection

        tasks.append(asyncio.create_task(consume(GRAPH.kind, handle_projection,
            stop_event=stop, route=GRAPH), name="paper-graph"))
    try:
        await stop.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await broker.close()
        await close_db()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
