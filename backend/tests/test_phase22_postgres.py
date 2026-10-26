"""Opt-in PostgreSQL 16 and real HTTP MCP acceptance in UUID test schemas.

Reuses the guarded phase21 test database fixture, never the application DB.
"""
from __future__ import annotations

import hashlib
import os
from uuid import uuid4

import pytest


@pytest.fixture(scope="module")
def event_loop_policy():
    import asyncio
    return asyncio.WindowsSelectorEventLoopPolicy() if os.name == "nt" else asyncio.DefaultEventLoopPolicy()

from test_phase21_postgres import database, migrate  # noqa: F401 - guarded pytest fixture
from test_mcp_protocol import running_server
from app.agent.state.definitions import RunEvent, RunTransitionConflict
from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.models.orm import Run, Thread
from app.models.workspace import WorkspaceProject, WorkspaceMaterial, WorkspaceVersion
from app.repositories.conversation import conversation_repository as repository

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE21_POSTGRES_TEST_URL"),
    reason="Guarded PostgreSQL 16 acceptance URL unset; real acceptance NOT executed")]


async def project_thread(db):
    async with db.scope() as session:
        await repository.ensure_user(session, "owner")
        project = WorkspaceProject(id=str(uuid4()), user_id="owner", name="Chat acceptance")
        session.add(project)
        await session.flush()
        version = WorkspaceVersion(project_id=project.id, reason="test", files={"main.tex": "test"}, main_file="main.tex")
        session.add(version)
        await session.flush()
        project.current_version_id = version.id
        thread = await repository.create_thread(session, user_id="owner", project_id=project.id)
        return project.id, thread.id


async def test_archive_migration_upgrades_existing_0010_schema(database):
    from sqlalchemy import text
    db = database
    # This is the UUID-owned disposable schema, never application tables.
    async with db.engine.begin() as connection:
        await connection.execute(text(f'ALTER TABLE "{db.schema}".threads DROP COLUMN archived_at'))
        await connection.execute(text(f'UPDATE "{db.schema}".alembic_version SET version_num = :revision'),
            {"revision": "0010_agent_state"})
    await migrate(db)
    async with db.engine.connect() as connection:
        assert await connection.scalar(text("SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema=:schema AND table_name='threads' AND column_name='archived_at'"),
            {"schema": db.schema}) == "YES"


async def test_chat_migration_title_archive_and_options_are_durable(database):
    db = database
    project_id, thread_id = await project_thread(db)
    options = {"allow_external_search": False, "retrieval_top_k": 3,
        "selected_paper_ids": [], "selected_material_ids": []}
    async with db.scope() as session:
        run = await repository.create_run(session, thread_id=thread_id, user_id="owner",
            goal="a" * 40 + "\nsecond line", input_scope={"research_options": options}, idempotency_key="first")
        run_id = run.id
    async with db.scope() as session:
        assert (await session.get(Thread, thread_id)).title == "a" * 30
        assert (await session.get(Run, run_id)).input_json["research_options"] == options
        await repository.update_thread(session, thread_id, user_id="owner", title="Manual research title")
    with pytest.raises(ValueError, match="queued"):
        async with db.scope() as session:
            await repository.update_thread(session, thread_id, user_id="owner", archived=True)
    async with db.scope() as session:
        await repository.transition_run(session, run_id, RunEvent.CANCEL, user_id="owner")
        await repository.update_thread(session, thread_id, user_id="owner", archived=True)
    with pytest.raises(ValueError, match="read-only"):
        async with db.scope() as session:
            await repository.create_run(session, thread_id=thread_id, user_id="owner", goal="blocked")
    async with db.scope() as session:
        assert [t.id for t in await repository.list_threads(session, user_id="owner", archived=True)] == [thread_id]
        assert not await repository.list_threads(session, user_id="owner")
        await repository.update_thread(session, thread_id, user_id="owner", archived=False)
        await repository.create_run(session, thread_id=thread_id, user_id="owner", goal="follow-up")
        assert (await session.get(Thread, thread_id)).title == "Manual research title"


async def test_material_mcp_over_real_http_and_postgres_without_sandbox(database, monkeypatch, tmp_path):
    from app.mcp_tools import server
    from app.mcp_tools.contracts import CONTRACTS, ToolFailure
    from app.agent.mcp.client import MCPClientManager
    db = database
    project_id, thread_id = await project_thread(db)
    material_id = str(uuid4())
    data = b"First evidence line\nSecond evidence line\n"
    monkeypatch.setattr(settings, "workspace_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "sandbox_enabled", False)
    folder = tmp_path / hashlib.sha256(b"owner").hexdigest() / project_id / "inputs"
    folder.mkdir(parents=True)
    (folder / f"{material_id}.txt").write_bytes(data)
    async with db.scope() as session:
        session.add(WorkspaceMaterial(id=material_id, project_id=project_id, filename="proof.txt",
            sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)))
        await session.flush()
        run = await repository.create_run(session, thread_id=thread_id, user_id="owner", goal="Read selected material",
            input_scope={"research_options": {"selected_material_ids": [material_id]}})
        run_id = run.id
        await repository.transition_run(session, run_id, RunEvent.CLAIM, user_id="owner")
    monkeypatch.setattr(server, "session_scope", db.scope)
    async with running_server(monkeypatch) as url:
        manager = MCPClientManager(url)
        assert len(await manager.discover()) == len(CONTRACTS)
        context = ToolContext(run_id=run_id, user_id="owner", thread_id=thread_id,
            tool_call_id="material-read", allowed_tools=["project_material_read"])
        result = await manager.execute("project_material_read",
            CONTRACTS["project_material_read"].args(material_id=material_id, max_chars=12), context)
        assert result["evidence"][0]["snippet"] == "First eviden"
        assert result["evidence"][0]["metadata"]["location"] == {"line": 1}
        assert result["next_cursor"] == "12"
        with pytest.raises(ToolFailure):
            await manager.execute("project_material_read",
                CONTRACTS["project_material_read"].args(material_id="unselected"),
                context.model_copy(update={"tool_call_id": "unselected"}))


async def test_dynamic_task_marker_is_durable_and_requires_observed_transition(database, monkeypatch):
    from app.agent.tools.workspace_request import request_workspace_task, WorkspaceTaskArgs
    from app.agent.middleware.workspace import WorkspaceTaskMiddleware
    from unittest.mock import AsyncMock
    import app.db as db_module
    db = database
    project_id, thread_id = await project_thread(db)
    async with db.scope() as session:
        run = await repository.create_run(session, thread_id=thread_id, user_id="owner", goal="Write a section")
        run_id = run.id
        original_input = dict(run.input_json)
        await repository.transition_run(session, run_id, RunEvent.CLAIM, user_id="owner")
    monkeypatch.setattr(db_module, "session_scope", db.scope)
    monkeypatch.setattr(settings, "sandbox_enabled", True)
    monkeypatch.setattr(WorkspaceTaskMiddleware, "before_agent", AsyncMock(
        return_value={"control": {"task_authorized": False}}))
    await request_workspace_task(WorkspaceTaskArgs(task_type="writing", target_path="main.tex", entire_file=True),
        ToolContext(run_id=run_id, user_id="owner", project_id=project_id, thread_id=thread_id))
    async with db.scope() as session:
        run = await session.get(Run, run_id)
        assert run.input_json == original_input
        assert run.state_json["workspace_task_scope"]["target_path"] == "main.tex"
    with pytest.raises(RunTransitionConflict):
        async with db.scope() as session:
            await repository.transition_run(session, run_id, RunEvent.COMPLETE)


@pytest.mark.skipif(os.environ.get("TEST_PHASE22_MODEL") != "1", reason="Real model opt-in required")
async def test_real_model_material_cards_survive_postgres_checkpoint_restart(database, monkeypatch, tmp_path):
    import asyncio
    from langchain_openai import ChatOpenAI
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.conninfo import make_conninfo
    from app.agent.mcp.client import MCPClientManager
    from app.agent.tools.capabilities import ToolRegistry
    from app.agent.runtime.core import AgentRuntime
    from app.agent.runtime.run_manager import DatabaseEventSink
    from app.agent.memory.history import HistoryReader
    from app.models.orm import Event
    from sqlalchemy import select
    from app.mcp_tools import server
    import app.agent.runtime.run_manager as manager_module
    import app.agent.runtime.core as core_module
    db = database
    project_id, thread_id = await project_thread(db)
    material_id = str(uuid4())
    content = ("Research acceptance fixture, not a published experimental result.\n"
        "Hypothesis: compare dense-only and dense-plus-BM25 retrieval on the same question set.\n"
        "Proposed metrics: Recall@5 and median retrieval latency. No measurements have been collected.\n").encode()
    monkeypatch.setattr(settings, "workspace_storage_dir", str(tmp_path))
    folder = tmp_path / hashlib.sha256(b"owner").hexdigest() / project_id / "inputs"
    folder.mkdir(parents=True)
    (folder / f"{material_id}.txt").write_bytes(content)
    options = {"allow_external_search": False, "retrieval_top_k": 5,
        "selected_paper_ids": [], "selected_material_ids": [material_id]}
    async with db.scope() as session:
        session.add(WorkspaceMaterial(id=material_id, project_id=project_id, filename="hypothesis.txt",
            sha256=hashlib.sha256(content).hexdigest(), size_bytes=len(content)))
        await session.flush()
        run = await repository.create_run(session, thread_id=thread_id, user_id="owner", goal="Propose a test",
            input_scope={"research_options": options})
        run_id = run.id
        await repository.transition_run(session, run_id, RunEvent.CLAIM)
    monkeypatch.setattr(server, "session_scope", db.scope)
    monkeypatch.setattr(manager_module, "session_scope", db.scope)
    dsn = make_conninfo(db.url.replace("postgresql+asyncpg://", "postgresql://"),
        options=f"-csearch_path={db.graph_schema}")
    model = ChatOpenAI(model=settings.chat_model, api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url, timeout=25, max_retries=0, temperature=0)
    captured = []
    original_stream = core_module.stream_response
    async def capture_stream(*args, **kwargs):
        response = await original_stream(*args, **kwargs)
        captured.append({"content": response.content, "tool_calls": response.tool_calls,
            "invalid_tool_calls": response.invalid_tool_calls, "metadata": response.response_metadata})
        return response
    monkeypatch.setattr(core_module, "stream_response", capture_stream)
    async with running_server(monkeypatch) as url:
        registry = ToolRegistry()
        await MCPClientManager(url).load(registry)
        async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
            await saver.setup()
            runtime = AgentRuntime(model=model, tools=registry, checkpointer=saver,
                events=DatabaseEventSink(run_id), allowed_tools={"project_material_read"})
            try:
                result = await asyncio.wait_for(runtime.invoke(run_id=run_id, thread_id=thread_id,
                user_id="owner", project_id=project_id, research_options=options,
                goal=f"请先调用 project_material_read 读取材料 {material_id}，然后提出且仅提出一个简短实验方案。"
                "必须引用工具返回的 evidence id，说明这是拟议实验，不能声称已有测量结果。"
                "最终JSON包含summary、claims、citations、experiments、risks、next_steps；"
                    "实验必须有title、objective、rationale、methods、datasets、evaluation、evidence_ids。"), timeout=75)
            except ValueError as exc:
                # These responses contain only the synthetic fixture above,
                # never application documents, credentials or request headers.
                pytest.fail(f"{exc}; synthetic response={str(captured[-1:] )[:3000]}")
            assert result["validation"]["valid"] and len(result["final_answer"]["experiments"]) == 1
            expected = result["final_answer"]
        async with AsyncPostgresSaver.from_conn_string(dsn) as reopened:
            page = await HistoryReader(reopened).page(thread_id, graph_version="agent-state-v1", latest=True)
            assert page["messages"][-1]["answer"] == expected
    async with db.scope() as session:
        events = list(await session.scalars(select(Event).where(Event.run_id == run_id).order_by(Event.seq)))
        assert any(event.type == "answer.delta" for event in events)
        assert any(event.type == "answer.validated" for event in events)
