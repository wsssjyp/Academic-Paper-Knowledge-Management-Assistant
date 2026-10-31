"""Async Postgres engine and session management for the application."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import TypeVar

from sqlalchemy import text
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings
from app.models.orm import Base


def _to_psycopg_dsn(url: str) -> str:
    """Return a psycopg-compatible DSN for LangGraph packages."""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


POSTGRES_DSN = settings.postgres_url
LANGGRAPH_DSN = _to_psycopg_dsn(settings.postgres_url)

engine: AsyncEngine = create_async_engine(
    POSTGRES_DSN,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# Session advisory leases can live for an entire graph execution. They must not
# consume the bounded pool used by authorization queries and transactions.
lease_engine = create_async_engine(POSTGRES_DSN, pool_pre_ping=True, poolclass=NullPool)
lease_session_factory = async_sessionmaker(lease_engine, class_=AsyncSession, expire_on_commit=False)


_T = TypeVar("_T")


async def await_db_cleanup(operation: Awaitable[_T]) -> _T:
    """Finish a DB cleanup operation before cancellation can close its connection.

    Shield alone leaves the query running when its caller is cancelled. Drain
    that same query even on repeated cancellation, then propagate cancellation.
    """
    cleanup = asyncio.ensure_future(operation)
    cancellation = None
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError as exc:
            cancellation = exc
    result = cleanup.result()
    if cancellation is not None:
        raise cancellation
    return result


async def create_schemas() -> None:
    """Create the application and LangGraph schemas when they are missing."""
    async with engine.begin() as connection:
        await connection.execute(
            text(f'CREATE SCHEMA IF NOT EXISTS "{settings.postgres_schema}"')
        )
        await connection.execute(
            text(f'CREATE SCHEMA IF NOT EXISTS "{settings.langgraph_schema}"')
        )


async def create_app_tables() -> None:
    """Create tables directly.

    Alembic owns production schema changes. This helper keeps local development
    and isolated integration tests fast without weakening the migration path.
    """
    await create_schemas()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def drop_app_tables() -> None:
    """Drop tables. Intended for isolated test databases only."""
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Yield a session and commit or roll back the surrounding transaction."""
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields a transactional session."""
    async with session_scope() as session:
        yield session


async def close_db() -> None:
    """Dispose the engine during application shutdown."""
    await engine.dispose()
    await lease_engine.dispose()

