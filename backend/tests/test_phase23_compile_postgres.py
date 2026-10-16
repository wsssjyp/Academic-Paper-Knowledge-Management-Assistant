"""Real PostgreSQL 16 compilation queue/transactions; sandbox/Redis are fakes.

UUID-owned migrated schemas are provided by the phase 21 guarded fixture.
These tests do not claim real OpenSandbox, TeX, Redis, or model acceptance.
"""
import asyncio
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from langgraph.store.memory import InMemoryStore
from sqlalchemy import func, select

from test_phase21_postgres import database
from test_phase20_postgres import event_loop_policy
from test_phase23_postgres import context

from app.agent.state.definitions import RunEvent
from app.models.orm import Artifact, Event, Run, Thread
from app.workspaces.schemas import DraftSave

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE21_POSTGRES_TEST_URL"),
    reason="Explicit isolated PostgreSQL 16 URL required; real sandbox not exercised")]


@pytest_asyncio.fixture
async def compilation_context(context, monkeypatch, tmp_path):
    import app.db
    from app.agent.runtime import run_manager
    from app.agent.sandbox import sandbox_manager
    from app.config import settings
    from app.services import redis_streams
    from app.workspaces import compilation
    ctx = context
    monkeypatch.setattr(compilation, "session_scope", ctx.db.scope)
    monkeypatch.setattr(run_manager, "session_scope", ctx.db.scope)
    monkeypatch.setattr(run_manager, "lease_engine", ctx.db.engine)
    monkeypatch.setattr(app.db, "session_scope", ctx.db.scope)
    monkeypatch.setattr(settings, "artifact_dir", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "sandbox_enabled", True)
    publication = AsyncMock()
    monkeypatch.setattr(redis_streams, "publish", publication)
    monkeypatch.setattr(run_manager, "publish", publication)
    # Only snapshot mounting and sandbox transport are mocked. Revision reads,
    # artifact metadata, Runs, queue locks and lifecycle audits use PostgreSQL.
    monkeypatch.setattr(ctx.workspace, "snapshot", AsyncMock(return_value={"fake_manifest": True}))
    proxy = SimpleNamespace(exit_code=0, block=None)
    async def upload(files):
        return [SimpleNamespace(error=None) for _ in files]
    async def execute(command, *, timeout):
        if proxy.block is not None:
            proxy.block.set()
            await asyncio.Event().wait()
        return SimpleNamespace(exit_code=proxy.exit_code, output="fake TeX output")
    proxy.aupload_files = AsyncMock(side_effect=upload)
    proxy.aexecute = AsyncMock(side_effect=execute)
    proxy.adownload_files = AsyncMock(return_value=[SimpleNamespace(error=None, content=b"%PDF-fake-test")])
    @asynccontextmanager
    async def task(*args, **kwargs):
        yield proxy
    monkeypatch.setattr(sandbox_manager, "task", task)
    monkeypatch.setattr(sandbox_manager, "proxy", lambda supplied_context: proxy)
    ctx.manager = run_manager.RunManager(SimpleNamespace(store=InMemoryStore()))
    ctx.compiler = compilation.compilation_service
    ctx.proxy, ctx.publication = proxy, publication
    return ctx


async def create(ctx, key, **changes):
    request = dict(draft_revision=0, main_file="main.tex", idempotency_key=key)
    request.update(changes)
    return await ctx.compiler.create(ctx.owner, ctx.project["id"], **request)


async def audit(ctx, run_id):
    async with ctx.db.scope() as session:
        return list(await session.scalars(select(Event.payload).where(Event.run_id == run_id,
            Event.type == "run.lifecycle").order_by(Event.seq)))


@pytest.mark.asyncio
async def test_real_concurrent_creation_idempotency_and_get_latest(compilation_context):
    ctx = compilation_context
    left, right = await asyncio.gather(create(ctx, "same"), create(ctx, "same"))
    assert left["id"] == right["id"] and left["status"] == "queued"
    async with ctx.db.scope() as session:
        assert await session.scalar(select(func.count()).select_from(Run)) == 1
        assert await session.scalar(select(func.count()).select_from(Thread)) == 1
    saved = await ctx.drafts.save(ctx.owner, ctx.project["id"], DraftSave(
        base_revision=0, files={"main.tex": "changed", "other.tex": "other"}, main_file="main.tex"))
    with pytest.raises(HTTPException) as error:
        await create(ctx, "same", draft_revision=saved["revision"])
    assert error.value.status_code == 409
    assert (await ctx.compiler.get(ctx.owner, ctx.project["id"], left["id"]))["id"] == left["id"]
    latest = await ctx.compiler.latest(ctx.owner, ctx.project["id"])
    assert latest["latest"]["id"] == left["id"] and latest["last_successful"] is None
    with pytest.raises(HTTPException) as error:
        await ctx.compiler.get("intruder", ctx.project["id"], left["id"])
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_real_queue_complete_fail_and_previous_success_persist(compilation_context):
    ctx = compilation_context
    first, second = await create(ctx, "success"), await create(ctx, "failure")
    assert (await ctx.manager.execute(second["id"]))["control"]["status"] == "queued"
    assert ctx.proxy.aexecute.await_count == 0
    result = await ctx.manager.execute(first["id"])
    assert result["compile"]["exit_code"] == 0
    complete = await ctx.compiler.get(ctx.owner, ctx.project["id"], first["id"])
    assert complete["status"] == "completed" and complete["delivery_status"] == "delivered"
    assert complete["checkpoint_id"] is None
    async with ctx.db.scope() as session:
        assert (await session.get(Thread, complete["thread_id"])).active_run_id is None
        assert await session.scalar(select(func.count()).select_from(Artifact).where(Artifact.run_id == first["id"])) == 3
    ctx.proxy.exit_code = 1
    await ctx.manager.execute(second["id"])
    failed = await ctx.compiler.get(ctx.owner, ctx.project["id"], second["id"])
    assert failed["status"] == "failed" and len(failed["output"]["artifacts"]) == 2
    latest = await ctx.compiler.latest(ctx.owner, ctx.project["id"])
    assert latest["latest"]["id"] == second["id"]
    assert latest["last_successful"]["id"] == first["id"]
    assert [item["new_status"] for item in await audit(ctx, first["id"])] == ["queued", "running", "completed"]
    assert [item["new_status"] for item in await audit(ctx, second["id"])] == ["queued", "running", "failed"]
    # Terminal delivery and duplicate Redis delivery never replay the compiler.
    await ctx.manager.execute(first["id"])
    await ctx.manager.execute(second["id"])
    assert ctx.proxy.aexecute.await_count == 2 and ctx.manager._runtimes == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
async def test_real_compilation_cancel_keeps_lifecycle_and_does_not_touch_graph(compilation_context, running):
    from app.agent.runtime.run_manager import RunManager
    ctx = compilation_context
    run = await create(ctx, "cancel")
    execution = None
    if running:
        ctx.proxy.block = asyncio.Event()
        execution = asyncio.create_task(ctx.manager.execute(run["id"]))
        await asyncio.wait_for(ctx.proxy.block.wait(), timeout=10)
    # A separate manager has no access to the executing process's task map.
    # The SQL cancellation watcher must stop the running deterministic task.
    canceller = RunManager(SimpleNamespace(store=InMemoryStore())) if running else ctx.manager
    await canceller.cancel(run["id"], user_id=ctx.owner)
    if execution is not None:
        await asyncio.wait_for(execution, timeout=10)
    cancelled = await ctx.compiler.get(ctx.owner, ctx.project["id"], run["id"])
    assert cancelled["status"] == "cancelled"
    async with ctx.db.scope() as session:
        assert (await session.get(Thread, cancelled["thread_id"])).active_run_id is None
    assert [item["new_status"] for item in await audit(ctx, run["id"])] == (["queued", "running", "cancelled"] if running else ["queued", "cancelled"])
    assert ctx.proxy.aexecute.await_count == int(running)
    assert ctx.manager._runtimes == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery", ["reconcile", "duplicate_delivery"])
async def test_real_restart_interrupts_running_compilation_without_replay(compilation_context, recovery):
    from app.agent.runtime.run_manager import RunManager
    from app.repositories.conversation import conversation_repository
    ctx = compilation_context
    run = await create(ctx, "stopped")
    async with ctx.db.scope() as session:
        assert await conversation_repository.claim_run(session, run["id"], observer=ctx.manager._observe_checkpoint)
    restarted = RunManager(SimpleNamespace(store=InMemoryStore()))
    if recovery == "reconcile":
        assert (await restarted.reconcile_stale_runs())["reconciled"] == 1
    else:
        assert (await restarted.execute(run["id"]))["control"]["status"] == "interrupted"
    interrupted = await ctx.compiler.get(ctx.owner, ctx.project["id"], run["id"])
    assert interrupted["status"] == "interrupted"
    assert [item["new_status"] for item in await audit(ctx, run["id"])] == ["queued", "running", "interrupted"]
    await restarted.execute(run["id"])
    assert ctx.proxy.aexecute.await_count == 0
    with pytest.raises(ValueError, match="explicitly authorized"):
        await restarted.retry(run["id"])
    async with ctx.db.scope() as session:
        assert (await session.get(Thread, run["thread_id"])).active_run_id is None
