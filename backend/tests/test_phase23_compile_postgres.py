"""Real PostgreSQL 16 compilation queue/transactions; sandbox is a fake.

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
    from app.workspaces import compilation
    ctx = context
    monkeypatch.setattr(compilation, "session_scope", ctx.db.scope)
    monkeypatch.setattr(run_manager, "session_scope", ctx.db.scope)
    monkeypatch.setattr(run_manager, "lease_engine", ctx.db.engine)
    monkeypatch.setattr(app.db, "session_scope", ctx.db.scope)
    monkeypatch.setattr(settings, "artifact_dir", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "sandbox_enabled", True)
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
    ctx.proxy = proxy
    return ctx


async def create(ctx, key, **changes):
    request = dict(draft_revision=0, main_file="main.tex", idempotency_key=key, confirmed=True)
    request.update(changes)
    return await ctx.compiler.create(ctx.owner, ctx.project["id"], **request)


async def audit(ctx, run_id):
    async with ctx.db.scope() as session:
        return list(await session.scalars(select(Event.payload).where(Event.run_id == run_id,
            Event.type == "run.lifecycle").order_by(Event.seq)))


@pytest.mark.asyncio
async def test_repeated_dispatch_does_not_repeat_compilation(compilation_context):
    from app.models.task_dispatch import TaskDispatch
    from app.services.task_dispatch import COMPILE, RUN, InvalidRoute

    ctx = compilation_context
    run = await create(ctx, "amqp-redelivery")
    async with ctx.db.scope() as session:
        dispatch_id = await session.scalar(select(TaskDispatch.id).where(
            TaskDispatch.kind == "run", TaskDispatch.target_id == run["id"]))
    assert dispatch_id
    ack = AsyncMock()
    with pytest.raises(InvalidRoute):
        await ctx.manager.execute_dispatch(dispatch_id, ack, expected_route=RUN.key)
    ack.assert_not_awaited()
    await ctx.manager.execute_dispatch(dispatch_id, ack, expected_route=COMPILE.key)
    await ctx.manager.execute_dispatch(dispatch_id, ack, expected_route=COMPILE.key)
    ack.assert_awaited_once()
    ctx.proxy.aexecute.assert_awaited_once()
    async with ctx.db.scope() as session:
        assert (await session.get(Run, run["id"])).status == "completed"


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
        assert not list(await session.scalars(select(Artifact).where(Artifact.run_id == first["id"], Artifact.expires_at.is_not(None))))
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
async def test_chat_compilation_survives_final_answer_failure_and_matches_exact_attempt(compilation_context):
    from datetime import timedelta
    from app.models.orm import utcnow
    from app.repositories.conversation import conversation_repository as repo
    from app.repositories.events import event_repository
    ctx = compilation_context
    async with ctx.db.scope() as session:
        thread = await repo.create_thread(session, user_id=ctx.owner, project_id=ctx.project["id"])
        run = await repo.create_run(session, user_id=ctx.owner, thread_id=thread.id,
            kind="async", goal="编译论文", input_scope={"project_id": ctx.project["id"]})
        await repo.transition_run(session, run.id, RunEvent.CLAIM, user_id=ctx.owner)
        await repo.transition_run(session, run.id, RunEvent.FAIL, user_id=ctx.owner)
        pdf = Artifact(thread_id=thread.id, run_id=run.id, user_id=ctx.owner,
            kind="workspace_pdf", path="/test/preserved.pdf", mime_type="application/pdf", expires_at=None)
        session.add(pdf)
        await session.flush()
        receipt = {"compile": {"exit_code": 0, "draft_revision": 0},
            "artifacts": [{"artifact_id": pdf.id, "name": "thesis-preview.pdf", "media_type": "application/pdf"}]}
        await event_repository.append(session, run_id=run.id, event_type="tool.finished",
            payload={"tool_name": "workspace_compile", "output": receipt})
        run_id, pdf_id = run.id, pdf.id
    latest = await ctx.compiler.latest(ctx.owner, ctx.project["id"])
    assert latest["last_successful"]["id"] == run_id
    assert latest["last_successful"]["output"] == receipt
    assert latest["last_successful"]["status"] == "completed"
    assert (await ctx.compiler.get(ctx.owner, ctx.project["id"], run_id))["output"] == receipt
    async with ctx.db.scope() as session:
        # A newer successful receipt with an unavailable/different PDF must not
        # borrow an older attempt's PDF simply because both share a parent Run.
        await event_repository.append(session, run_id=run_id, event_type="tool.finished",
            payload={"tool_name": "workspace_compile", "output": {
                "compile": {"exit_code": 0, "draft_revision": 1},
                "artifacts": [{"artifact_id": "missing-pdf"}]}})
    latest = await ctx.compiler.latest(ctx.owner, ctx.project["id"])
    assert latest["latest"]["output"]["compile"]["draft_revision"] == 1
    assert latest["last_successful"]["output"] == receipt
    with pytest.raises(HTTPException) as error:
        await ctx.compiler.latest("intruder", ctx.project["id"])
    assert error.value.status_code == 404
    async with ctx.db.scope() as session:
        (await session.get(Artifact, pdf_id)).expires_at = utcnow() - timedelta(seconds=1)
    assert (await ctx.compiler.latest(ctx.owner, ctx.project["id"]))["last_successful"] is None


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
