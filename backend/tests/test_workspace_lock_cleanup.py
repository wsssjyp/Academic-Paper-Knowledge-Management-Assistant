"""Cancellation must not close a lease while its unlock query is running."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("lock_kind", ["workspace", "shared", "sandbox_user", "sandbox_command"])
@pytest.mark.parametrize("cancel_count", [1, 2])
async def test_cancel_during_unlock_drains_query_before_connection_close(monkeypatch, lock_kind, cancel_count):
    from app.workspaces import service, shared
    from app.agent.sandbox import persistent

    unlocking, finish_unlock, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    operations = []
    in_progress = False

    async def execute(statement, params=None):
        nonlocal in_progress
        if "pg_advisory_unlock" in str(statement):
            in_progress = True
            unlocking.set()
            try:
                await finish_unlock.wait()
                operations.append("unlocked")
            finally:
                in_progress = False

    async def scalar(statement, params=None):
        return True

    connection = SimpleNamespace(execute=execute, scalar=scalar)

    @asynccontextmanager
    async def lease():
        try:
            yield connection
        finally:
            closed.set()
            if in_progress:
                raise RuntimeError("cannot close: another operation is in progress")
            operations.append("closed")

    monkeypatch.setattr(service, "lease_session_factory", lease)
    monkeypatch.setattr(shared, "lease_session_factory", lease)
    monkeypatch.setattr(persistent, "lease_engine", SimpleNamespace(connect=lease))
    manager = object.__new__(persistent.PersistentSandboxManager)
    locks = {
        "workspace": service.user_execution_lock,
        "shared": shared.manual_write,
        "sandbox_user": manager.user_lock,
        "sandbox_command": manager.command_lock,
    }

    async def run():
        async with locks[lock_kind]("cleanup-test-user"):
            pass
        pytest.fail("Cancellation must propagate after unlocking")

    owner = asyncio.create_task(run())
    try:
        await asyncio.wait_for(unlocking.wait(), 2)
        for _ in range(cancel_count):
            owner.cancel()
            await asyncio.sleep(0)
        assert not closed.is_set(), "Connection closed before unlock completed"
        finish_unlock.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(owner, 2)
        assert operations == ["unlocked", "closed"]
    finally:
        finish_unlock.set()
        await asyncio.gather(owner, return_exceptions=True)


@pytest.mark.asyncio
async def test_cleanup_preserves_database_error():
    from app.db import await_db_cleanup

    async def fail():
        raise RuntimeError("unlock failed")

    with pytest.raises(RuntimeError, match="unlock failed"):
        await await_db_cleanup(fail())


@pytest.mark.asyncio
async def test_cleanup_returns_query_result():
    from app.db import await_db_cleanup

    async def query():
        return "released"

    assert await await_db_cleanup(query()) == "released"
