"""Explicit, scoped history maintenance. Default is a read-only plan.

Examples (run from backend):
  python scripts/context_history_backfill.py --user-id USER --thread-id THREAD
  python scripts/context_history_backfill.py --user-id USER --thread-id THREAD --apply
  python scripts/context_history_backfill.py --user-id USER --thread-id THREAD --apply --index-vectors

Apply requires migration 0018 and existing LangGraph tables. It does not run
schema setup, application cutover, deployment, cleanup or user-visible tasks.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select
from app.db import LANGGRAPH_DSN, session_scope
from app.models.orm import Run, Thread


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--user-id", required=True)
    command.add_argument("--thread-id", required=True, action="append", help="Explicitly selected owned conversation; repeatable")
    command.add_argument("--apply", action="store_true", help="Write only the selected rebuildable projections")
    command.add_argument("--index-vectors", action="store_true", help="Also send selected projected chunks to embedding/Qdrant")
    command.add_argument("--max-pages", type=int, default=10)
    command.add_argument("--page-size", type=int, default=100)
    command.add_argument("--index-limit", type=int, default=10)
    return command


async def run(args):
    if not 1 <= args.max_pages <= 10000 or not 1 <= args.page_size <= 200 or not 1 <= args.index_limit <= 1000:
        raise ValueError("Invalid maintenance batch limits")
    selected = list(dict.fromkeys(args.thread_id))
    plans = []
    async with session_scope() as session:
        for identifier in selected:
            thread = await session.scalar(select(Thread).where(Thread.id == identifier, Thread.user_id == args.user_id))
            if thread is None or (thread.metadata_json or {}).get("deleted_at"):
                raise ValueError("A selected conversation is unavailable for this owner")
            count = await session.scalar(select(func.count()).select_from(Run).where(Run.thread_id == identifier, Run.user_id == args.user_id))
            plans.append({"thread_id": identifier, "graph_version": thread.graph_version, "runs": count})
    if not args.apply:
        return {"mode": "read_only_plan", "user_id": args.user_id, "conversations": plans,
            "would_write": ["context_history_sources", "context_history_chunks", "context_history_jobs"],
            "would_index_vectors": bool(args.index_vectors), "max_pages_per_thread": args.max_pages,
            "notice": "No checkpoint setup, projection, embedding, Qdrant write or application switch was performed."}

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from app.agent.memory.history import HistoryReader
    from app.agent.context.history import HistoryService
    from app.agent.context.history_index import HistoryVectorIndex
    vector = HistoryVectorIndex() if args.index_vectors else None
    service = HistoryService(vector_index=vector)
    results = []
    try:
        async with AsyncPostgresSaver.from_conn_string(LANGGRAPH_DSN) as saver:
            reader = HistoryReader(saver)
            for plan in plans:
                class ScopedReader:
                    async def page(self, thread_id, **kwargs):
                        return await reader.page(thread_id, graph_version=plan["graph_version"], **kwargs)
                outcome = await service.backfill(args.user_id, plan["thread_id"], ScopedReader(),
                    limit=args.page_size, max_pages=args.max_pages)
                if args.index_vectors:
                    outcome["vector_jobs_completed"] = await service.process_index_jobs(limit=args.index_limit,
                        user_id=args.user_id, thread_id=plan["thread_id"])
                results.append({"thread_id": plan["thread_id"], **outcome})
    finally:
        if vector:
            await vector.close()
    return {"mode": "applied_scoped_projection", "results": results,
        "notice": "Only rebuildable history projections were written. No deployment or application switch was performed."}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run(parser().parse_args())), ensure_ascii=False, indent=2))
