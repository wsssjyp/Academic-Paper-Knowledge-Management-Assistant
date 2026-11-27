"""Dispatch graph reconciliation from committed paper changes."""

import asyncio
import logging
from datetime import timedelta

from neo4j.exceptions import DriverError, Neo4jError

from app.config import settings
from app.db import session_scope
from app.models.orm import utcnow
from app.services.graph_generation import note_projection_change
from app.services.graph_projection import project_current_paper
from app.services.graph_retrieval import driver
from app.services.ingestion_claim import paper_claim
from app.services.task_dispatch import GRAPH, consume_intent, schedule, schedule_diagnostic

logger = logging.getLogger(__name__)
RETRY_DELAYS = (10, 30, 120, 600)


async def enqueue_projection(session, paper_id):
    await note_projection_change(session)
    await schedule(session, GRAPH.kind, paper_id)


async def record_paper_change(session, paper_id):
    if settings.graph_projection_enabled:
        await enqueue_projection(session, paper_id)
    else:
        await note_projection_change(session)


async def handle_projection(dispatch_id, acknowledge=None):
    async with session_scope() as session:
        row = await consume_intent(session, GRAPH.kind, dispatch_id, lock=False)
        if row is None:
            return
        paper_id = row.target_id

    # The paper lock is always taken before the dispatch lock. The upload and
    # deletion paths hold the same paper lock when scheduling a new intent.
    async with paper_claim(paper_id), session_scope() as session:
        row = await consume_intent(session, GRAPH.kind, dispatch_id)
        if row is None:
            return
        try:
            async with asyncio.timeout(10), driver() as graph:
                await project_current_paper(graph, paper_id)
        except (DriverError, Neo4jError, TimeoutError) as exc:
            attempts = row.execution_attempts + 1
            row.consumed_at = utcnow()
            row.execution_attempts = attempts
            await session.flush()
            if attempts <= len(RETRY_DELAYS):
                logger.warning("graph_projection_retry paper_id=%s attempt=%d error_type=%s",
                               paper_id, attempts, type(exc).__name__)
                await schedule(
                    session, GRAPH.kind, paper_id,
                    when=utcnow() + timedelta(seconds=RETRY_DELAYS[attempts - 1]),
                    execution_attempts=attempts,
                )
            else:
                await schedule_diagnostic(
                    session, GRAPH, paper_id, stage="projection", error_code=type(exc).__name__,
                )
                logger.error("graph_projection_exhausted paper_id=%s", paper_id)
        else:
            row.consumed_at = utcnow()
    if acknowledge is not None:
        await acknowledge()
