from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.services import run_event_wakeups as wakeups


@pytest.mark.asyncio
async def test_run_wakeup_is_deduplicated_and_only_published_after_commit(monkeypatch):
    emitted = []
    monkeypatch.setattr(wakeups, "run_event_wakeups", SimpleNamespace(running=True, committed=emitted.append))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with async_sessionmaker(engine)() as session:
            await session.execute(text("SELECT 1"))
            wakeups.wake_run_after_commit(session, "rolled-back")
            await session.rollback()
            assert not emitted

            await session.execute(text("SELECT 1"))
            wakeups.wake_run_after_commit(session, "committed")
            wakeups.wake_run_after_commit(session, "committed")
            assert not emitted
            await session.commit()
            assert emitted == ["committed"]
    finally:
        await engine.dispose()
