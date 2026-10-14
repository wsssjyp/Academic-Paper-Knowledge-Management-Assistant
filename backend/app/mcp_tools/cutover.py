"""Explicit maintenance cutover; run only after stopping old Workers."""
import argparse
import asyncio
from sqlalchemy import select
from app.config import settings
from app.db import session_scope, close_db
from app.models.orm import Run
from app.agent.state.lifecycle import transition_run
from app.agent.state.definitions import RunEvent
from app.repositories.events import event_repository

async def cutover(*, workers_stopped: bool) -> int:
    if settings.accept_new_runs or not workers_stopped:
        raise RuntimeError("Set ACCEPT_NEW_RUNS=false and stop old Workers before cutover")
    async with session_scope() as session:
        runs = (await session.execute(select(Run).where(Run.status.in_(
            ["queued", "running", "waiting_for_approval", "waiting_for_input"])))).scalars().all()
        for run in runs:
            await transition_run(session, run.id, RunEvent.MAINTENANCE_INTERRUPT)
            run.error = "MCP migration requires a new run"
            run.state_json = {**(run.state_json or {}), "mcp_cutover_requires_restart": True}
            await event_repository.append(session, run.id, "run.interrupted",
                {"reason": "mcp_cutover_requires_restart", "status": "interrupted"})
        return len(runs)

async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers-stopped", action="store_true")
    args = parser.parse_args()
    try:
        print(f"Interrupted {await cutover(workers_stopped=args.workers_stopped)} legacy runs")
    finally:
        await close_db()

if __name__ == "__main__":
    asyncio.run(main())
