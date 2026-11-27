"""LangGraph Postgres checkpointer and store lifecycle."""

from __future__ import annotations

import logging
import asyncio
from contextlib import AsyncExitStack
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.config import settings
from app.db import LANGGRAPH_DSN
from pypika import PostgreSQLQuery

logger = logging.getLogger(__name__)


class AgentResources:
    """Own the checkpointer and long-term store used by the compiled graph."""

    def __init__(self) -> None:
        self.checkpointer: Any = None
        self.store: Any = None
        self.backend = "memory"
        self._stack = AsyncExitStack()
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._lock:
            if self.checkpointer is not None and self.store is not None:
                return
            await self._initialize_postgres()

    async def _initialize_postgres(self) -> None:
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            from langgraph.store.postgres.aio import AsyncPostgresStore

            checkpointer = await self._stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(LANGGRAPH_DSN)
            )
            await checkpointer.setup()
            if settings.checkpoint_cache_enabled:
                checkpointer = await self._with_checkpoint_cache(checkpointer)
            store = await self._stack.enter_async_context(
                AsyncPostgresStore.from_conn_string(
                    LANGGRAPH_DSN,
                    pool_config={
                        "min_size": settings.langgraph_pool_min_size,
                        "max_size": settings.langgraph_pool_max_size,
                    },
                )
            )
            await store.setup()
            self.checkpointer = checkpointer
            self.store = store
            self.backend = "postgres"
            logger.info("LangGraph Postgres checkpointer/store initialized")
        except Exception:
            logger.exception("LangGraph Postgres initialization failed")
            await self._stack.aclose()
            self._stack = AsyncExitStack()
            self.checkpointer = None
            self.store = None
            self.backend = "unavailable"
            raise RuntimeError("Persistent conversation storage is unavailable")

    async def _with_checkpoint_cache(self, checkpointer):
        from redis.asyncio import Redis
        from app.agent.checkpoint_cache import CacheAsideCheckpointSaver
        from app.agent.checkpoint_cache.versions import PostgresCheckpointVersions

        versions = await PostgresCheckpointVersions.connect(LANGGRAPH_DSN)
        self._stack.push_async_callback(versions.close)
        if not await versions.ready():
            logger.warning("Checkpoint cache not installed/ready; using native PostgreSQL Saver")
            return checkpointer
        timeout = settings.checkpoint_cache_timeout_seconds
        redis = Redis.from_url(settings.checkpoint_cache_redis_url or settings.redis_url,
            decode_responses=False, socket_connect_timeout=timeout, socket_timeout=timeout)
        self._stack.push_async_callback(redis.aclose)
        return CacheAsideCheckpointSaver(checkpointer, versions, redis,
            key_prefix=settings.checkpoint_cache_key_prefix,
            ttl_seconds=settings.checkpoint_cache_ttl_seconds,
            timeout_seconds=timeout,
            max_entry_bytes=settings.checkpoint_cache_max_entry_bytes)

    def use_test_memory(self) -> None:
        """Explicit dependency injection for isolated tests, never an error fallback."""
        self.checkpointer = InMemorySaver()
        self.store = InMemoryStore()
        self.backend = "memory"

    async def close(self) -> None:
        await self._stack.aclose()
        self.checkpointer = None
        self.store = None
        self.backend = "unavailable"


agent_resources = AgentResources()

