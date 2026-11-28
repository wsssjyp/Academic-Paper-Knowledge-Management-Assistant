"""Durable queue contracts without contacting production infrastructure."""
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_mock_engine
from sqlalchemy.dialects import postgresql

from app.models.orm import Run, Thread, Event
from app.agent.state.definitions import GRAPH_VERSION
from app.repositories.conversation import ConversationRepository


def result(value):
    return SimpleNamespace(scalar_one_or_none=lambda: value)


def session_for(thread, run=None, results=()):
    pending = list(results)
    rows = {Run: run}
    if run is not None and run.user_id is None:
        run.user_id = thread.user_id
    async def get(model, key, **kwargs):
        return thread if model is Thread else rows.get(model)
    def add(row):
        if isinstance(row, Run):
            rows[Run] = row
            row.id = row.id or "generated-run"
    async def execute(query):
        sql = str(query)
        if "threads" in sql and "FOR UPDATE" not in sql:
            return result(thread)
        if "tool_operations" in sql or "tool_approvals" in sql:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
        if "runs" in sql and "FOR UPDATE" in sql:
            return result(rows[Run])
        return result(pending.pop(0) if pending else thread)
    async def scalar(query):
        sql = str(query)
        if "workspace_projects" in sql:
            return SimpleNamespace(id="project", user_id=thread.user_id)
        if "max(" in sql:
            return 0
        if query.column_descriptions[0]["name"] == "thread_id":
            return thread.id
        candidate = pending.pop(0) if pending else None
        return candidate.id if isinstance(candidate, Run) else candidate
    return SimpleNamespace(get=get, scalar=AsyncMock(side_effect=scalar), add=Mock(side_effect=add),
                           flush=AsyncMock(), execute=AsyncMock(side_effect=execute))


def new_thread(**kwargs):
    return Thread(id="thread", user_id="user", project_id=None,
        graph_version=GRAPH_VERSION, active_run_id=None, next_run_sequence=1, **kwargs)


@pytest.mark.asyncio
async def test_enqueue_allocates_sequence_and_stable_message_without_history_write():
    thread = new_thread()
    session = session_for(thread, results=[thread])
    run = await ConversationRepository().create_run(session, thread_id="thread", user_id="user", goal="first")
    assert run.queue_sequence == 1 and thread.next_run_sequence == 2
    assert len(run.user_message_id) == 36
    assert run.input_json["goal"] == "first"
    assert run.input_json["intent_router"]["mode"] in {"off", "on"}
    assert session.add.call_count == 2 and session.add.call_args_list[0].args[0] is run
    assert isinstance(session.add.call_args_list[1].args[0], Event)
    assert run.lifecycle_revision == 1
    assert any("FOR UPDATE" in str(call.args[0]) for call in session.execute.call_args_list)
    assert "task_dispatches" in str(session.execute.call_args.args[0])


@pytest.mark.asyncio
async def test_idempotent_replay_keeps_message_and_sequence():
    thread = new_thread()
    existing = Run(id="original", input_json={"goal": "first"}, mode="normal", kind="async",
        parent_run_id=None, user_message_id="stable", queue_sequence=1)
    session = session_for(thread, results=[thread, existing])
    run = await ConversationRepository().create_run(session, thread_id="thread", user_id="user",
        goal="first", idempotency_key="request")
    assert run is existing and thread.next_run_sequence == 1
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_router_snapshot_is_fixed_on_admission_and_idempotent_replay(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "intent_router_mode", "on")
    monkeypatch.setattr(settings, "intent_router_model", "router-test-model")
    thread = new_thread()
    run = await ConversationRepository().create_run(session_for(thread, results=[thread, None]),
        thread_id="thread", user_id="user", goal="first", idempotency_key="request")
    assert run.input_json["intent_router"]["mode"] == "on"
    assert run.input_json["intent_router"]["model"] == "router-test-model"
    monkeypatch.setattr(settings, "intent_router_mode", "off")
    replay = await ConversationRepository().create_run(session_for(thread, results=[thread, run]),
        thread_id="thread", user_id="user", goal="first", idempotency_key="request")
    assert replay is run and replay.input_json["intent_router"]["mode"] == "on"


@pytest.mark.asyncio
async def test_crosspaper_strategy_is_server_pinned_and_old_runs_keep_legacy_semantics(monkeypatch):
    from app.config import settings
    from app.services.crosspaper_evidence import LEGACY_STRATEGY, OPTIMIZED_STRATEGY

    repo = ConversationRepository()
    thread = new_thread()
    scope = {"research_options": {}, "crosspaper_strategy": "untrusted"}
    monkeypatch.setattr(settings, "crosspaper_evidence_enabled", True)
    monkeypatch.setattr(settings, "crosspaper_latency_optimization_enabled", True)
    run = await repo.create_run(session_for(thread, results=[thread, None]), thread_id="thread",
        user_id="user", goal="first", input_scope=scope, idempotency_key="request")
    assert run.input_json["crosspaper_strategy"] == OPTIMIZED_STRATEGY

    monkeypatch.setattr(settings, "crosspaper_latency_optimization_enabled", False)
    replay = await repo.create_run(session_for(thread, results=[thread, run]), thread_id="thread",
        user_id="user", goal="first", input_scope=scope, idempotency_key="request")
    assert replay is run and replay.input_json["crosspaper_strategy"] == OPTIMIZED_STRATEGY
    new_run = await repo.create_run(session_for(thread, results=[thread]), thread_id="thread",
        user_id="user", goal="next", input_scope=scope)
    assert new_run.input_json["crosspaper_strategy"] == LEGACY_STRATEGY

    old = Run(input_json={"goal": "first", "research_options": {}}, mode="normal", kind="async")
    replayed_old = await repo.create_run(session_for(thread, results=[thread, old]), thread_id="thread",
        user_id="user", goal="first", input_scope=scope, idempotency_key="before-feature")
    assert replayed_old is old and "crosspaper_strategy" not in old.input_json


@pytest.mark.asyncio
async def test_child_admission_disables_router_even_when_global_on(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "intent_router_mode", "on")
    thread = new_thread()
    run = await ConversationRepository().create_run(session_for(thread, results=[thread]),
        thread_id="thread", user_id="user", goal="child", parent_run_id="parent")
    assert run.input_json["intent_router"]["mode"] == "off"


@pytest.mark.asyncio
async def test_idempotent_key_rejects_changed_payload():
    thread = new_thread()
    existing = Run(input_json={"goal": "other"}, mode="normal", kind="async", parent_run_id=None)
    session = session_for(thread, results=[thread, existing])
    with pytest.raises(ValueError, match="different request"):
        await ConversationRepository().create_run(session, thread_id="thread", user_id="user",
            goal="first", idempotency_key="request")
    assert thread.next_run_sequence == 1


@pytest.mark.asyncio
async def test_workspace_scope_is_part_of_idempotency_and_project_is_fixed():
    thread = new_thread()
    thread.project_id = "project"
    existing = Run(input_json={"goal": "first", "project_id": "project", "target_path": "a.tex"},
        mode="normal", kind="async", parent_run_id=None)
    repo = ConversationRepository()
    repo.validate_project = AsyncMock()
    with pytest.raises(ValueError, match="different request"):
        await repo.create_run(session_for(thread, results=[thread, existing]), thread_id="thread", user_id="user",
            goal="first", idempotency_key="request", input_scope={"project_id": "project", "target_path": "b.tex"})
    with pytest.raises(ValueError, match="cannot be changed"):
        await repo.create_run(session_for(thread, results=[thread]), thread_id="thread", user_id="user",
            goal="first", input_scope={"project_id": "other"})


@pytest.mark.asyncio
async def test_first_project_binding_is_limited_to_empty_conversation():
    thread = new_thread()
    repo = ConversationRepository()
    repo.validate_project = AsyncMock()
    with pytest.raises(ValueError, match="empty conversation"):
        await repo.create_run(session_for(thread, results=[thread, "previous-run"]), thread_id="thread",
            user_id="user", goal="first", input_scope={"project_id": "project"})
    assert thread.project_id is None


@pytest.mark.asyncio
async def test_active_interrupt_blocks_next_queue_run():
    thread = new_thread()
    thread.active_run_id = "waiting"
    run = Run(id="next", thread_id="thread", status="queued")
    session = session_for(thread, run, [thread])
    assert not await ConversationRepository().claim_run(session, "next")
    assert thread.active_run_id == "waiting"


@pytest.mark.asyncio
async def test_only_earliest_queue_entry_can_claim():
    thread = new_thread()
    run = Run(id="later", thread_id="thread", status="queued")
    first = Run(id="first", thread_id="thread", status="queued")
    session = session_for(thread, run, [thread, first, None])
    assert not await ConversationRepository().claim_run(session, "later")
    assert thread.active_run_id is None


@pytest.mark.asyncio
async def test_undelivered_result_blocks_execution_even_without_active_marker():
    thread = new_thread()
    run = Run(id="next", thread_id="thread", status="queued")
    session = session_for(thread, run, [thread, run, "undelivered"])
    assert not await ConversationRepository().claim_run(session, "next")
    assert session.scalar.await_count >= 3


@pytest.mark.asyncio
async def test_claim_and_release_only_own_active_identity():
    thread = new_thread()
    run = Run(id="first", thread_id="thread", status="queued")
    session = session_for(thread, run, [thread, run, None])
    repo = ConversationRepository()
    assert await repo.claim_run(session, "first")
    assert thread.active_run_id == "first"
    thread.active_run_id = "someone-else"
    await repo.release_run(session, "first")
    assert thread.active_run_id == "someone-else"


@pytest.mark.asyncio
async def test_legacy_conversation_and_other_user_cannot_enqueue():
    thread = new_thread()
    thread.graph_version = "legacy"
    repo = ConversationRepository()
    with pytest.raises(ValueError, match="Legacy"):
        await repo.create_run(session_for(thread, results=[thread]), thread_id="thread", user_id="user", goal="first")
    with pytest.raises(ValueError, match="Thread not found"):
        await repo.create_run(session_for(thread, results=[thread]), thread_id="thread", user_id="other", goal="first")


def test_fresh_database_initial_migration_does_not_create_future_columns(monkeypatch):
    migration = Path(__file__).parents[1] / "alembic/versions/0001_initial.py"
    spec = importlib.util.spec_from_file_location("initial_phase20_test", migration)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    emitted = []
    bind = create_mock_engine("postgresql://", lambda sql, *args, **kwargs:
        emitted.append(str(sql.compile(dialect=postgresql.dialect()))))
    monkeypatch.setattr(module.op, "get_bind", lambda: bind)
    monkeypatch.setattr(module.op, "execute", lambda sql: None)
    module.upgrade()
    threads = next(sql for sql in emitted if "CREATE TABLE" in sql and ".threads" in sql)
    runs = next(sql for sql in emitted if "CREATE TABLE" in sql and ".runs" in sql)
    assert "project_id" not in threads and "graph_version" not in threads
    assert "queue_sequence" not in runs and "idempotency_key" not in runs
    papers = next(sql for sql in emitted if "CREATE TABLE" in sql and ".papers" in sql)
    assert "experiments" not in papers and "research_relations" not in papers
    assert not any("CREATE TABLE" in sql and ".memory_" in sql for sql in emitted)
    assert not any("CREATE TABLE" in sql and any(name in sql for name in
        (".context_history_", ".structured_memory_", ".agent_subtasks", ".user_sandboxes")) for sql in emitted)


@pytest.mark.asyncio
async def test_run_get_has_no_execution_or_delivery_side_effect(monkeypatch):
    from app.api import runs
    timestamp = datetime.now(timezone.utc)
    run = Run(id="first", thread_id="thread", user_id="user", status="completed", mode="normal", kind="async",
        delivery_status="pending", queue_sequence=1, user_message_id="stable", input_json={}, state_json={},
        created_at=timestamp, updated_at=timestamp)
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user", AsyncMock(return_value=run))
    initializer = AsyncMock(side_effect=AssertionError("GET must not execute"))
    monkeypatch.setattr(runs.agent_service, "initialize", initializer)
    response = await runs.get_run("first", session=object(), current_user=SimpleNamespace(id="user"))
    assert response["delivery_status"] == "pending"
    initializer.assert_not_called()


@pytest.mark.asyncio
async def test_async_admission_does_not_wait_for_broker(monkeypatch):
    from app.api import runs
    from app.schemas import RunCreate
    from app.services import task_dispatch
    thread = new_thread()
    run = Run(id="first", status="queued")
    monkeypatch.setattr(runs.conversation_repository, "get_thread", AsyncMock(return_value=thread))
    enqueue = AsyncMock(return_value=run)
    monkeypatch.setattr(runs.conversation_repository, "create_run", enqueue)
    publish = AsyncMock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(task_dispatch.broker, "publish", publish)
    monkeypatch.setattr(runs.settings, "accept_new_runs", True)
    session = SimpleNamespace(commit=AsyncMock())
    await runs.create_run("thread", RunCreate(goal="first", idempotency_key="request"),
        idempotency_key=None, session=session, current_user=SimpleNamespace(id="user"))
    assert run.status == "queued"
    publish.assert_not_awaited()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_message_post_is_disabled_after_ownership_check(monkeypatch):
    from app.api import threads
    from app.schemas import MessageCreate
    from fastapi import HTTPException
    monkeypatch.setattr(threads.conversation_repository, "get_thread", AsyncMock(return_value=new_thread()))
    write = AsyncMock(side_effect=AssertionError("no independent history writes"))
    monkeypatch.setattr(threads.conversation_repository, "add_message", write)
    with pytest.raises(HTTPException) as failure:
        await threads.add_message("thread", MessageCreate(content="first"),
            session=object(), current_user=SimpleNamespace(id="user"))
    assert failure.value.status_code == 410
    write.assert_not_called()


@pytest.mark.asyncio
async def test_history_rejects_non_owner_before_resource_initialization(monkeypatch):
    from app.api import threads
    from fastapi import HTTPException
    monkeypatch.setattr(threads.conversation_repository, "get_thread", AsyncMock(return_value=None))
    initialize = AsyncMock(side_effect=AssertionError("no resource initialization for unauthorized reads"))
    monkeypatch.setattr(threads.agent_resources, "initialize", initialize)
    with pytest.raises(HTTPException) as failure:
        await threads.list_messages("thread", cursor=None, limit=50,
            session=object(), current_user=SimpleNamespace(id="other"))
    assert failure.value.status_code == 404
    initialize.assert_not_called()


def test_public_run_state_hides_credentials_without_hiding_approval_arguments():
    from app.api.runs import _public_state
    state = _public_state({
        "runtime_context": {"user_id": "user", "api_key": "private"},
        "interrupt": {"tool_calls": [{"arguments": {
            "paper_id": "paper", "content": "draft", "api_key": "private", "service_token": "private",
        }}]},
        "control": {"project_id": "project", "auth_context": {"token": "private"}},
        "todo": [{"text": "draft chapter", "status": "pending"}],
    })
    assert "runtime_context" not in state
    assert state["control"] == {"project_id": "project"}
    assert state["interrupt"]["tool_calls"][0]["arguments"] == {"paper_id": "paper", "content": "draft"}


@pytest.mark.asyncio
async def test_sse_waits_for_delivery_before_terminal(monkeypatch):
    from contextlib import asynccontextmanager
    from app.api import runs
    timestamp = datetime.now(timezone.utc)
    pending = Run(id="first", thread_id="thread", user_id="user", status="completed", mode="normal", kind="async",
        delivery_status="pending", queue_sequence=1, user_message_id="stable", input_json={}, state_json={},
        created_at=timestamp, updated_at=timestamp)
    delivered = Run(id="first", thread_id="thread", user_id="user", status="completed", mode="normal", kind="async",
        delivery_status="delivered", queue_sequence=1, user_message_id="stable", input_json={}, state_json={},
        created_at=timestamp, updated_at=timestamp)
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr(runs, "session_scope", scope)
    monkeypatch.setattr(runs, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(runs.conversation_repository, "get_run_for_user", AsyncMock(return_value=pending))
    read = AsyncMock(side_effect=[pending, delivered])
    monkeypatch.setattr(runs.conversation_repository, "get_run", read)
    monkeypatch.setattr(runs.event_repository, "list_after", AsyncMock(return_value=[]))
    response = await runs.stream_events(SimpleNamespace(is_disconnected=AsyncMock(return_value=False)),
        "first", last_event_id=None, current_user=SimpleNamespace(id="user"))
    items = [item async for item in response.body_iterator]
    assert len(items) == 1 and "event: run.terminal" in items[0]
    assert read.await_count == 2
