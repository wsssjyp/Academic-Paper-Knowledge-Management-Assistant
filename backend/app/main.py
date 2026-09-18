"""FastAPI application entry point."""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.agent.orchestrator import agent_orchestrator
from app.routers import (
    agent,
    graph,
    papers,
    recommendation_threads,
    recommendations,
    research_profile,
)
from app.repositories.agent import agent_store
from app.services.agent_worker import agent_worker
from app.services.conversation_store import conversation_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="论文助手",
    version="0.1.0",
    description="AI/ML paper knowledge management assistant",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(papers.router)
app.include_router(agent.router)
app.include_router(graph.router)
app.include_router(recommendations.router)
app.include_router(recommendation_threads.router)
app.include_router(research_profile.router)


@app.on_event("startup")
async def startup() -> None:
    """Ensure required directories and services are initialized on startup."""
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    logger.info("Upload directory: %s", settings.upload_path)

    try:
        conversation_store.init_schema()
    except Exception:
        logger.exception("SQLite recommendation store initialization failed")
        raise

    try:
        agent_store.init_schema()
        agent_worker.handler = agent_orchestrator.run
        await agent_worker.start()
    except Exception:
        logger.exception("SQLite agent store or worker initialization failed")
        raise

    from app.services.graph_store import graph_store
    from app.services.vector_store import vector_store

    await graph_store.init_schema()
    try:
        vector_store.init_collection()
    except Exception as exc:
        logger.error("Qdrant initialization failed: %s", exc)
    logger.info("Neo4j schema and Qdrant collection initialization finished")


@app.on_event("shutdown")
async def shutdown() -> None:
    """Stop in-process Agent workers before the application exits."""
    await agent_worker.stop()


@app.get("/api/health")
async def health_check() -> dict:
    """Simple liveness check."""
    return {"status": "ok", "version": "0.1.0"}
