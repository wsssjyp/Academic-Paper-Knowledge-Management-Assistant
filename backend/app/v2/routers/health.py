"""Health and readiness endpoints for the v2 API."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from qdrant_client import QdrantClient
from redis.asyncio import Redis
from sqlalchemy import text

from app.config import settings
from app.v2.db import engine

router = APIRouter(prefix="/api/v2", tags=["system"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Return process liveness without checking dependencies."""
    return {"status": "ok", "service": "paper-assistant-v2"}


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
        qdrant_client.get_collections()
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
    payload = {
        "status": status,
        "service": "paper-assistant-v2",
        "dependencies": {
            "postgres": database,
            "redis": redis_status,
            "qdrant": qdrant_status,
        },
    }
    if status != "ok":
        return JSONResponse(status_code=503, content=payload)
    return payload
