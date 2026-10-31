"""HTTP scope, opt-in and same-Run recovery contracts, without live services."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api import context, runs
from app.config import settings
from test_context_history import db  # Reuse the explicitly isolated SQL fixture.
from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles


@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kwargs):
    # SQLite autoincrements only the literal INTEGER primary-key type.
    return "INTEGER"


def application():
    app = FastAPI()
    app.include_router(context.router)
    app.include_router(runs.router)
    session = SimpleNamespace(commit=AsyncMock())
    app.dependency_overrides[context.get_session] = lambda: session
    app.dependency_overrides[context.get_current_user] = lambda: SimpleNamespace(id="owner")
    return app, session


@pytest.mark.asyncio
async def test_disabled_status_hides_controls_without_initializing_storage(monkeypatch):
    app, _ = application()
    monkeypatch.setattr(settings, "context_management_enabled", False)
    monkeypatch.setattr(context.conversation_repository, "get_thread", AsyncMock(return_value=SimpleNamespace()))
    initialize = AsyncMock(side_effect=AssertionError("storage should not initialize"))
    monkeypatch.setattr(context.agent_resources, "initialize", initialize)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v2/threads/t/context")
        assert response.status_code == 200 and response.json()["enabled"] is False
        assert (await client.post("/api/v2/threads/t/context/compact", json={"idempotency_key": "k"})).status_code == 409
    initialize.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["", "/read?reference=history-v1:forged:1:hash"])
async def test_context_endpoints_hide_other_users_threads(monkeypatch, path):
    app, _ = application()
    monkeypatch.setattr(settings, "context_management_enabled", True)
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(context.conversation_repository, "get_thread", lookup)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v2/threads/foreign/context" + path)
    assert response.status_code == 404
    assert lookup.await_args.kwargs["user_id"] == "owner"


@pytest.mark.asyncio
async def test_manual_endpoint_uses_durable_idempotent_queue_and_no_message_write(monkeypatch):
    app, session = application()
    monkeypatch.setattr(settings, "context_management_enabled", True)
    monkeypatch.setattr(settings, "accept_new_runs", True)
    monkeypatch.setattr(context.conversation_repository, "get_thread", AsyncMock(return_value=SimpleNamespace()))
    now = datetime.now(timezone.utc)
    run = SimpleNamespace(id="r", thread_id="t", user_id="owner", status="queued", mode="normal", kind="context",
        delivery_status="pending", queue_sequence=1, user_message_id=None, checkpoint_id=None, artifact_id=None,
        parent_run_id=None, done_at=None, delivered_at=None, input_json={}, output_json=None, state_json={},
        error=None, created_at=now, updated_at=now)
    admission = AsyncMock(return_value=run)
    monkeypatch.setattr(context.conversation_repository, "create_run", admission)
    publish = AsyncMock()
    monkeypatch.setattr(context, "publish", publish)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v2/threads/t/context/compact", json={"idempotency_key": "once"})
    assert response.status_code == 202
    assert response.json()["user_message_id"] is None
    assert admission.await_args.kwargs["kind"] == "context"
    assert admission.await_args.kwargs["idempotency_key"] == "once"
    session.commit.assert_awaited_once()
    publish.assert_awaited_once()


@pytest.mark.asyncio
async def test_context_recovery_resume_keeps_run_and_interrupt_identity(monkeypatch):
    app, _ = application()
    monkeypatch.setattr(settings, "accept_new_runs", True)
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user", AsyncMock(return_value=SimpleNamespace(id="r")))
    manager = SimpleNamespace(resume=AsyncMock(side_effect=ValueError("stale context recovery")))
    monkeypatch.setattr(runs.agent_service, "initialize", AsyncMock())
    monkeypatch.setattr(runs.agent_service, "run_manager", manager)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v2/runs/r/resume", json={"type": "context_recovery", "interrupt_id": "i", "checkpoint_id": "c"})
    assert response.status_code == 409
    assert manager.resume.await_args.args[0] == "r"
    assert manager.resume.await_args.args[1]["type"] == "context_recovery"
    assert manager.resume.await_args.args[1]["interrupt_id"] == "i"


def test_context_state_projection_preserves_readable_source_references():
    result = context.public_context({"context_state": {"summary": {"source_message_ids": ["m"]},
        "source_refs": {"m": "history-v1:id:1:hash"}, "branches": []}})
    assert result["summary"]["sources"] == [{"message_id": "m", "reference": "history-v1:id:1:hash"}]


@pytest.mark.asyncio
async def test_sql_admission_keeps_context_run_message_null_and_key_idempotent(db):
    from app.models.orm import Event, Message, Thread, Run
    from sqlalchemy import select, func
    async with db() as session:
        connection = await session.connection()
        await connection.run_sync(lambda conn: Event.__table__.create(conn))
        await connection.run_sync(lambda conn: Message.__table__.create(conn))
        thread = await session.get(Thread, "t1")
        thread.project_id, thread.next_run_sequence = None, 2
        first = await session.get(Run, "r1")
        first.status, first.delivery_status = "completed", "delivered"
        await session.flush()
        kwargs = dict(thread_id="t1", user_id="u1", goal="整理上下文", kind="context",
            input_scope={"execution_kind": "context_compact"}, idempotency_key="compact-once")
        admitted = await context.conversation_repository.create_run(session, **kwargs)
        repeated = await context.conversation_repository.create_run(session, **kwargs)
        assert admitted.id == repeated.id
        assert admitted.user_message_id is None
        assert (await session.scalar(select(Run.user_message_id).where(Run.id == admitted.id))) is None
        assert await session.scalar(select(func.count()).select_from(Message)) == 0
        assert thread.title != "整理上下文"


@pytest.mark.asyncio
async def test_sql_admission_cannot_queue_maintenance_behind_context_pause(db):
    from app.models.orm import Thread, Run
    async with db() as session:
        thread = await session.get(Thread, "t1")
        thread.project_id, thread.active_run_id = None, "r1"
        active = await session.get(Run, "r1")
        active.status = "waiting_for_input"
        active.state_json = {"interrupt": {"type": "context_recovery"}}
        await session.flush()
        with pytest.raises(ValueError, match="Resume context recovery"):
            await context.conversation_repository.create_run(session, thread_id="t1", user_id="u1",
                goal="整理上下文", kind="context", idempotency_key="must-not-queue")
