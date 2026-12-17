"""FastAPI entry point for the paper assistant application."""

from __future__ import annotations

import logging
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.agent.service import agent_service
from app.db import close_db, create_app_tables, create_schemas
from app.api import (
    artifacts,
    auth,
    health,
    papers,
    profile,
    recommendations,
    runs,
    settings as settings_router,
    threads,
    workspaces,
    workspace_skills,
    workspace_execution,
    memory,
    memory_entries,
    sandbox,
    context,
)
from app.services.workers import worker_supervisor
from app.services.run_event_wakeups import run_event_wakeups

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def reap_user_sandboxes():
    """Idle reclamation uses execution activity, never page polling."""
    from app.agent.sandbox import sandbox_manager
    while True:
        await asyncio.sleep(60)
        try:
            await sandbox_manager.reap_idle()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("sandbox idle reconciliation failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize schemas and release resources on shutdown."""
    try:
        await create_schemas()
        if settings.auto_create_tables:
            await create_app_tables()
    except Exception:
        logger.exception(
            "database initialization failed; readiness will report degraded"
        )
    try:
        await agent_service.initialize()
    except Exception:
        logger.exception("agent runtime failed to initialize")
    sandbox_reaper = None
    run_event_wakeups.start()
    try:
        await worker_supervisor.start()
        sandbox_reaper = (asyncio.create_task(reap_user_sandboxes())
            if settings.sandbox_enabled and settings.sandbox_user_enabled else None)
        logger.info("application initialized")
        yield
    finally:
        if sandbox_reaper:
            sandbox_reaper.cancel()
            await asyncio.gather(sandbox_reaper, return_exceptions=True)
        await worker_supervisor.stop()
        await run_event_wakeups.stop()
        await agent_service.close()
        await close_db()


app = FastAPI(
    title="论文助手",
    version="2.0.0",
    description="Postgres + Redis + Qdrant + LangGraph paper research assistant",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(artifacts.router)
app.include_router(papers.router)
app.include_router(threads.router)
app.include_router(runs.router)
app.include_router(recommendations.router)
app.include_router(profile.router)
app.include_router(settings_router.router)
app.include_router(workspaces.router)
app.include_router(workspace_skills.router)
app.include_router(workspace_execution.router)
app.include_router(memory.router)
app.include_router(memory_entries.router)
app.include_router(sandbox.router)
app.include_router(context.router)
