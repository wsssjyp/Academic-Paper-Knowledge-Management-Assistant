"""FastAPI entry point for the paper assistant application."""

from __future__ import annotations

import logging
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
)
from app.services.workers import worker_supervisor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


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
    await worker_supervisor.start()
    logger.info("application initialized")
    try:
        yield
    finally:
        await worker_supervisor.stop()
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
