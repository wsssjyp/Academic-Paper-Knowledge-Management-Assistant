"""Opt-in PostgreSQL 16 acceptance; unset URL means SKIPPED, not passed.

Run from backend after starting the dedicated acceptance compose::

    $env:PHASE20_POSTGRES_TEST_URL = 'postgresql+asyncpg://phase20_test:phase20_test@127.0.0.1:15432/phase20_test'
    python -m pytest tests/test_phase20_postgres.py -q -rs

Only loopback databases with both phase20 and test in their name are accepted.
Every test owns random application/LangGraph schemas; teardown drops only those
schemas. No database, existing application schema, or shared Store is cleared.
Actual migration scripts run in a subprocess, with their version table isolated
into the owned schema. Models are translated to that schema in SQLAlchemy.

These checks exercise real PostgreSQL, Checkpoint and Store protocols. Model
outputs are scripted. They do NOT accept real LLM/MCP/sandbox/Redis workers,
container app deployment, process-kill recovery, or SSE/browser integration.
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from importlib.metadata import version
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE20_POSTGRES_TEST_URL"),
    reason="PHASE20_POSTGRES_TEST_URL unset: real PostgreSQL acceptance NOT executed",
)]
BACKEND = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def event_loop_policy():
    if os.name == "nt":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def guarded_url(raw: str):
    url = make_url(raw)
    if (url.drivername not in {"postgresql", "postgresql+asyncpg"}
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.database or not re.fullmatch(r"[a-z0-9_]{1,63}", url.database)
            or "phase20" not in url.database or "test" not in url.database
            or "prod" in url.database or url.query):
        raise ValueError("Refusing database: use a loopback phase20 test database URL without query options")
    return url


async def migrate(db, target):
    # env.py owns the real engine and migrations. Only the version table's
    # schema is customized to prevent collision with any existing test run.
    script = "\n".join([
        "import os", "from alembic import command, context", "from alembic.config import Config",
        "original = context.configure",
        "def configure(*args, **kwargs):",
        "    kwargs['version_table_schema'] = os.environ['POSTGRES_SCHEMA']",
        "    return original(*args, **kwargs)",
        "context.configure = configure",
        "command.upgrade(Config('alembic.ini'), os.environ['PHASE20_MIGRATION_TARGET'])",
    ])
    env = {**os.environ, "POSTGRES_URL": db.url, "POSTGRES_SCHEMA": db.app_schema,
        "LANGGRAPH_SCHEMA": db.graph_schema, "PHASE20_MIGRATION_TARGET": target,
        "PYTHONIOENCODING": "utf-8"}
    try:
        process = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script],
            cwd=str(BACKEND), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=90)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("Alembic acceptance migration exceeded 90 seconds") from exc
    diagnostic = process.stdout.decode("utf-8", errors="replace")
    password = make_url(db.url).password
    if password:
        diagnostic = diagnostic.replace(password, "<redacted>")
    assert process.returncode == 0, diagnostic[-6000:]


@pytest_asyncio.fixture
async def isolated_db():
    raw = os.environ.get("PHASE20_POSTGRES_TEST_URL")
    if not raw:
        pytest.skip("Explicit PostgreSQL acceptance URL is required")
    url = guarded_url(raw)
    assert version("deepagents") == "0.7.23", "Acceptance requires the project-pinned DeepAgents SDK"
    suffix = uuid4().hex
    app_schema, graph_schema = f"phase20_test_app_{suffix}", f"phase20_test_graph_{suffix}"
    engine = create_async_engine(url.set(drivername="postgresql+asyncpg"), pool_pre_ping=True)
    db = SimpleNamespace(engine=engine, app_schema=app_schema, graph_schema=graph_schema,
        url=url.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False),
        plain_url=url.set(drivername="postgresql").render_as_string(hide_password=False))
    async with engine.begin() as connection:
        actual_db = await connection.scalar(text("SELECT current_database()"))
        assert actual_db == url.database, "Connected database does not match the guarded URL"
        server = int(await connection.scalar(text("SHOW server_version_num")))
        assert 160000 <= server < 170000, "This acceptance gate requires PostgreSQL 16"
        await connection.execute(text(f'CREATE SCHEMA "{app_schema}"'))
        await connection.execute(text(f'CREATE SCHEMA "{graph_schema}"'))
    from app.models.orm import APP_SCHEMA
    db.sessions = async_sessionmaker(engine.execution_options(schema_translate_map={APP_SCHEMA: app_schema}), expire_on_commit=False)
    @asynccontextmanager
    async def session_scope():
        async with db.sessions() as session:
            async with session.begin():
                yield session
    db.session_scope = session_scope
    try:
        yield db
    finally:
        # Validate again immediately before cleanup. No user-provided SQL names
        # are interpolated; only this fixture's UUID-derived schemas are removed.
        guarded_url(raw)
        assert re.fullmatch(r"phase20_test_app_[0-9a-f]{32}", app_schema)
        assert re.fullmatch(r"phase20_test_graph_[0-9a-f]{32}", graph_schema)
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT current_database()")) == url.database
            await connection.execute(text(f'DROP SCHEMA "{app_schema}" CASCADE'))
            await connection.execute(text(f'DROP SCHEMA "{graph_schema}" CASCADE'))
        await engine.dispose()


@pytest_asyncio.fixture
async def postgres(isolated_db, monkeypatch):
    db = isolated_db
    await migrate(db, "head")
    from psycopg.conninfo import make_conninfo
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres.aio import AsyncPostgresStore
    import app.db as application_db
    import app.agent.memory.updates as updates
    import app.workspaces.service as workspace
    monkeypatch.setattr(application_db, "session_scope", db.session_scope)
    monkeypatch.setattr(application_db, "session_factory", db.sessions)
    monkeypatch.setattr(updates, "session_scope", db.session_scope)
    # Preserve the real advisory-lock implementation, directed at this DB.
    monkeypatch.setattr(workspace, "lease_session_factory", db.sessions)
    dsn = make_conninfo(db.plain_url, options=f"-csearch_path={db.graph_schema}")
    async with AsyncExitStack() as stack:
        db.saver = await stack.enter_async_context(AsyncPostgresSaver.from_conn_string(dsn))
        await db.saver.setup()
        db.store = await stack.enter_async_context(AsyncPostgresStore.from_conn_string(dsn))
        await db.store.setup()
        yield db


@pytest.mark.parametrize("upgrade_path", ["empty_to_head", "0007_to_head"])
@pytest.mark.asyncio
async def test_real_alembic_upgrade_paths(isolated_db, upgrade_path):
    db = isolated_db
    if upgrade_path == "0007_to_head":
        await migrate(db, "0007_workspace_skills")
        async with db.engine.connect() as connection:
            old = set(await connection.scalars(text("SELECT column_name FROM information_schema.columns WHERE table_schema=:schema AND table_name='threads'"), {"schema": db.app_schema}))
            assert "graph_version" not in old and "project_id" not in old
    await migrate(db, "head")
    async with db.engine.connect() as connection:
        revision = await connection.scalar(text(f'SELECT version_num FROM "{db.app_schema}".alembic_version'))
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        expected_head = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini"))).get_current_head()
        assert revision == expected_head
        columns = set(await connection.scalars(text("SELECT column_name FROM information_schema.columns WHERE table_schema=:schema AND table_name='threads'"), {"schema": db.app_schema}))
        assert {"project_id", "graph_version", "active_run_id", "next_run_sequence"} <= columns
        tables = set(await connection.scalars(text("SELECT table_name FROM information_schema.tables WHERE table_schema=:schema"), {"schema": db.app_schema}))
        assert {"memory_documents", "memory_revisions", "memory_update_jobs"} <= tables


async def owned_project(db):
    from app.repositories.conversation import ConversationRepository
    from app.models.workspace import WorkspaceProject
    user_id, other_user = "phase20-user-" + uuid4().hex, "phase20-other-" + uuid4().hex
    repo = ConversationRepository()
    async with db.session_scope() as session:
        await repo.ensure_user(session, user_id)
        await repo.ensure_user(session, other_user)
        project = WorkspaceProject(user_id=user_id, name="Acceptance project")
        session.add(project)
        await session.flush()
        project_id = project.id
    return user_id, other_user, project_id


@pytest.mark.asyncio
async def test_real_sql_idempotency_project_ownership_and_active_serialization(postgres):
    db = postgres
    from app.repositories.conversation import ConversationRepository
    repo = ConversationRepository()
    user, other_user, project = await owned_project(db)
    async with db.session_scope() as session:
        thread = await repo.create_thread(session, user_id=user, project_id=project)
        thread_id = thread.id
    async def enqueue():
        async with db.session_scope() as session:
            run = await repo.create_run(session, thread_id=thread_id, user_id=user, goal="first", idempotency_key="same-request")
            return run.id, run.user_message_id, run.queue_sequence
    results = await asyncio.gather(enqueue(), enqueue())
    assert results[0] == results[1] and results[0][2] == 1
    first_id = results[0][0]
    async with db.session_scope() as session:
        second = await repo.create_run(session, thread_id=thread_id, user_id=user, goal="second", idempotency_key="second-request")
        second_id = second.id
        assert second.queue_sequence == 2
    async with db.session_scope() as session:
        with pytest.raises(ValueError, match="different request"):
            await repo.create_run(session, thread_id=thread_id, user_id=user, goal="changed", idempotency_key="same-request")
    async with db.session_scope() as session:
        with pytest.raises(ValueError, match="Project not found"):
            await repo.create_thread(session, user_id=other_user, project_id=project)
        with pytest.raises(ValueError, match="Thread not found"):
            await repo.create_run(session, thread_id=thread_id, user_id=other_user, goal="forbidden")
    async with db.session_scope() as session:
        assert await repo.claim_run(session, first_id)
        from app.agent.state.definitions import RunEvent
        from app.agent.state.lifecycle import CheckpointObservation
        async def observed(run):
            return CheckpointObservation(run.id, "checkpoint", ("interrupt",))
        await repo.transition_run(session, first_id, RunEvent.WAIT_INPUT, observer=observed)
        await repo.update_run(session, first_id, checkpoint_id="checkpoint",
            state={"interrupt": {"interrupt_id": "interrupt"}})
    async with db.session_scope() as session:
        assert not await repo.claim_run(session, second_id)
        await repo.transition_run(session, first_id, RunEvent.RESUME_INPUT, observer=observed,
            user_id=user, expected_checkpoint_id="checkpoint", expected_interrupt_id="interrupt")
        await repo.transition_run(session, first_id, RunEvent.COMPLETE, observer=observed)
        await repo.update_run(session, first_id, delivery_status="pending")
        await repo.release_run(session, first_id)
    async with db.session_scope() as session:
        assert not await repo.claim_run(session, second_id)
        await repo.update_run(session, first_id, delivery_status="delivered")
    async with db.session_scope() as session:
        assert await repo.claim_run(session, second_id)


class ScriptedModel:
    def __init__(self):
        self.calls = 0
    def bind_tools(self, tools):
        return self
    async def ainvoke(self, messages):
        from langchain_core.messages import AIMessage
        self.calls += 1
        return AIMessage(content='{"summary":"scripted result","claims":[],"citations":[]}')


@pytest.mark.asyncio
async def test_real_checkpoints_multi_round_paging_and_zero_business_calls(postgres, monkeypatch):
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    from app.agent.memory.history import HistoryReader
    db, model = postgres, ScriptedModel()
    thread_id = str(uuid4())
    runtime = AgentRuntime(model=model, tools=ToolRegistry(), checkpointer=db.saver, store=db.store)
    await runtime.invoke(run_id=str(uuid4()), thread_id=thread_id, user_id="test", goal="first")
    reader = HistoryReader(db.saver, db.store)
    first = await reader.page(thread_id, limit=1)
    await runtime.invoke(run_id=str(uuid4()), thread_id=thread_id, user_id="test", goal="second")
    calls = model.calls
    async def forbidden(*args, **kwargs):
        raise AssertionError("read-only history invoked persistent writes or a business model")
    for name in ("aput", "aput_writes", "adelete_thread"):
        monkeypatch.setattr(db.saver, name, forbidden)
    monkeypatch.setattr(db.store, "aput", forbidden)
    monkeypatch.setattr(model, "ainvoke", forbidden)
    second = await reader.page(thread_id, cursor=first["next_cursor"])
    assert second["checkpoint_id"] == first["checkpoint_id"]
    complete = await reader.page(thread_id)
    assert [m["role"] for m in complete["messages"]] == ["user", "assistant", "user", "assistant"]
    assert len({m["id"] for m in complete["messages"]}) == 4
    assert (await reader.state(thread_id))["control"]["status"] == "completed"
    assert model.calls == calls


@pytest.mark.asyncio
async def test_real_pending_writes_and_failed_task_projection(postgres):
    from langchain_core.messages import AIMessage, HumanMessage
    from langgraph.graph import START, END, StateGraph
    from app.agent.state import AgentState
    from app.agent.memory.history import HistoryReader
    builder = StateGraph(AgentState)
    async def succeeded(_):
        return {"messages": [AIMessage(id="pending-answer", content="durable pending result")]}
    async def failed(_):
        raise RuntimeError("acceptance failure")
    builder.add_node("succeeded", succeeded)
    builder.add_node("failed", failed)
    for node in ("succeeded", "failed"):
        builder.add_edge(START, node)
        builder.add_edge(node, END)
    graph = builder.compile(checkpointer=postgres.saver)
    thread_id = str(uuid4())
    config = {"configurable": {"thread_id": thread_id}}
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage(id="user", content="go")]}, config)
    native = await graph.aget_state(config)
    reader = HistoryReader(postgres.saver)
    page, state = await reader.page(thread_id), await reader.state(thread_id)
    assert [m["id"] for m in page["messages"]].count("pending-answer") == 1
    assert state["next"] == list(native.next)
    assert {t["id"] for t in state["tasks"]} == {t.id for t in native.tasks}


@pytest.mark.asyncio
async def test_real_store_revision_prepared_recovery_and_hash_validation(postgres, monkeypatch):
    from fastapi import HTTPException
    from app.agent.memory.updates import NotesService, digest
    from app.agent.memory.backends import MemoryBackendRouter, memory_path
    db = postgres
    user, other_user, project = await owned_project(db)
    service = NotesService()
    service.bind_store(db.store)
    initial = await service.get(user, project)
    original_commit = MemoryBackendRouter.commit
    async def unavailable(*args, **kwargs):
        raise RuntimeError("Injected Store write outage after SQL preparation")
    monkeypatch.setattr(MemoryBackendRouter, "commit", unavailable)
    with pytest.raises(RuntimeError, match="Store write outage"):
        await service.edit(user, project, base_revision=initial["revision"], content="## 研究目标与约束\n\nHuman correction")
    monkeypatch.setattr(MemoryBackendRouter, "commit", original_commit)
    recovered = await service.get(user, project)
    assert recovered["revision"] == initial["revision"] + 1
    assert "Human correction" in recovered["content"]
    assert digest(recovered["content"]) == recovered["content_hash"]
    with pytest.raises(HTTPException) as conflict:
        await service.edit(user, project, base_revision=initial["revision"], content="stale")
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as forbidden:
        await service.get(other_user, project)
    assert forbidden.value.status_code == 404
    async with db.session_scope() as session:
        await service.router(user, project).commit(memory_path(project), "tampered", session)
    with pytest.raises(HTTPException) as mismatch:
        await service.get(user, project)
    assert mismatch.value.status_code == 503
    async with db.session_scope() as session:
        await service.router(user, project).commit(memory_path(project), recovered["content"], session)
    revisions = await service.revisions(user, project)
    assert len(revisions) == 2 and all(r["status"] == "committed" for r in revisions)


@pytest.mark.asyncio
async def test_real_partial_project_overview_update_and_idempotent_retry(postgres, monkeypatch):
    from app.agent.memory.updates import NotesService
    from app.agent.memory.backends import MemoryBackendRouter, ROOT_NOTE
    from app.repositories.memory_updates import register_event
    from app.models.memory_updates import MemoryUpdateJob
    import app.agent.llm as llm
    db = postgres
    user, _, project = await owned_project(db)
    service = NotesService()
    service.bind_store(db.store)
    await service.get(user, project)
    event = "workspace:acceptance:" + uuid4().hex
    async with db.session_scope() as session:
        first = await register_event(session, user_id=user, project_id=project, source_event_id=event, sources={"kind": "workspace_updated"})
        repeated = await register_event(session, user_id=user, project_id=project, source_event_id=event, sources={"kind": "workspace_updated"})
        assert first.id == repeated.id
        job_id = first.id
    def forbidden_model():
        raise AssertionError("workspace-fact synchronization must not invoke a research model")
    monkeypatch.setattr(llm, "build_chat_model", forbidden_model)
    original_commit = MemoryBackendRouter.commit
    async def fail_overview(self, path, content, session):
        if path == ROOT_NOTE:
            raise RuntimeError("Injected overview-only outage")
        return await original_commit(self, path, content, session)
    monkeypatch.setattr(MemoryBackendRouter, "commit", fail_overview)
    assert await service.process_pending() == 1
    async with db.session_scope() as session:
        failed = await session.get(MemoryUpdateJob, job_id)
        assert failed.status == "retry_pending" and failed.step == "overview"
    project_after_partial = await service.get(user, project)
    monkeypatch.setattr(MemoryBackendRouter, "commit", original_commit)
    assert (await service.retry(user, job_id))["status"] == "pending"
    assert await service.process_pending() == 1
    project_after_retry = await service.get(user, project)
    assert project_after_retry["revision"] == project_after_partial["revision"]
    async with db.session_scope() as session:
        applied = await session.get(MemoryUpdateJob, job_id)
        assert applied.status == "applied" and applied.step == "done"
    assert (await service.retry(user, job_id))["status"] == "applied"
    assert await service.process_pending() == 0
