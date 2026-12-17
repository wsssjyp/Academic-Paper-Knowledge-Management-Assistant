"""Inspect queues and re-arm SQL delivery during a stopped-worker cutover."""
import argparse
import asyncio
import json

from sqlalchemy import case, func, select, update

from app.db import session_scope
from app.models.orm import utcnow
from app.models.task_dispatch import IngestionJob, TaskDispatch
from app.services.task_dispatch import PAPER_KINDS, RUN_KINDS, TASK_KINDS
from app.services.task_queue_health import outbox_snapshot

LANES = {"paper": PAPER_KINDS, "paper_parse": ("paper_parse",),
         "paper_ingest": ("paper",), "paper_graph": ("paper_graph",),
         "run": RUN_KINDS, "all": TASK_KINDS}


async def main(kind, rearm):
    kinds = LANES[kind]
    report = {"lanes": list(kinds), "outbox": await outbox_snapshot(kinds)}
    async with session_scope() as session:
        pending = TaskDispatch.consumed_at.is_(None) & TaskDispatch.kind.in_(kinds)
        if set(kinds) & set(PAPER_KINDS):
            retries = await session.scalar(select(func.count()).select_from(IngestionJob).where(
                IngestionJob.status == "queued", IngestionJob.error_code.is_not(None)))
            report["paper_retry_pending"] = retries
        if rearm:
            now = utcnow()
            paper_next_at = func.greatest(now, func.coalesce(
                select(IngestionJob.next_at).where(
                    IngestionJob.upload_id == TaskDispatch.target_id).scalar_subquery(), now))
            next_at = case((TaskDispatch.kind == "run", now), else_=paper_next_at)
            result = await session.execute(update(TaskDispatch).where(pending).values(
                next_at=next_at, failures=0, routing_blocked=False))
            report["rearmed"] = result.rowcount
    print(json.dumps(report, sort_keys=True))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=tuple(LANES))
    parser.add_argument("--rearm-stopped-workers", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.kind, args.rearm_stopped_workers))
