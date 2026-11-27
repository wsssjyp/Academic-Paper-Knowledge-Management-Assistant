"""Health and readiness endpoints for the API."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from qdrant_client import QdrantClient
from redis.asyncio import Redis
from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.services.task_queue_health import snapshot as task_queue_snapshot

router = APIRouter(prefix="/api/v2", tags=["system"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Return process liveness without checking dependencies."""
    return {"status": "ok", "service": "paper-assistant"}


@router.get("/health")
async def readiness() -> dict:
    """Return readiness with dependency status and no external model calls."""
    database = "ok"
    redis_status = "ok"
    qdrant_status = "ok"
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        database = f"error: {type(exc).__name__}"

    client = Redis.from_url(settings.redis_url)
    try:
        await client.ping()
    except Exception as exc:
        redis_status = f"error: {type(exc).__name__}"
    finally:
        await client.aclose()

    qdrant_client = QdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key,
        check_compatibility=False,
    )
    try:
        collections = qdrant_client.get_collections().collections
        collection_names = {item.name for item in collections}
        if settings.qdrant_collection not in collection_names:
            qdrant_status = "missing_collection"
    except Exception as exc:
        qdrant_status = f"error: {type(exc).__name__}"
    finally:
        close = getattr(qdrant_client, "close", None)
        if callable(close):
            close()

    status = (
        "ok"
        if database == "ok" and redis_status == "ok" and qdrant_status == "ok"
        else "degraded"
    )
    model_status = (
        "ok"
        if settings.resolved_chat_api_key and settings.resolved_embedding_api_key
        else "missing_credentials"
    )
    from app.agent.mcp.client import MCPClientManager
    try:
        await MCPClientManager().discover()
        mcp_status = "ok"
    except Exception:
        mcp_status = "unavailable"
        status = "degraded"
    queues = await task_queue_snapshot()
    if queues["status"] != "ok":
        status = "degraded"
    payload = {
        "status": status,
        "service": "paper-assistant",
        "dependencies": {
            "postgres": database,
            "redis": redis_status,
            "qdrant": qdrant_status,
            "models": model_status,
            "mcp": mcp_status,
            "rabbitmq": queues["broker"]["status"],
            "task_queue": queues["status"],
        },
        "task_queue": queues,
    }
    if status != "ok":
        return JSONResponse(status_code=503, content=payload)
    return payload
