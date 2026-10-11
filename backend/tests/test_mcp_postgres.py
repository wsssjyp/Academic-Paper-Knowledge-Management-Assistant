"""Opt-in real Postgres transaction tests in an isolated, temporary schema.
Set TEST_MCP_POSTGRES_URL to a dedicated disposable database; no production DSN fallback.
"""
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
import pytest_asyncio
from sqlalchemy import text, select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app import db
from app.models.orm import Base, APP_SCHEMA, User, Thread, Run, ToolOperation, ToolApproval, PaperRelation, Paper, Direction
from app.mcp_tools import server
from app.mcp_tools.contracts import ToolFailure
from app.mcp_tools.security import operation_id
from app.repositories.tool_operations import prepare_approval, decide_approvals

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(
    not os.environ.get("TEST_MCP_POSTGRES_URL"), reason="Dedicated Postgres integration DSN not configured")]

@pytest_asyncio.fixture
async def database(monkeypatch):
    schema = "mcp_test_" + uuid4().hex
    engine = create_async_engine(os.environ["TEST_MCP_POSTGRES_URL"],
        execution_options={"schema_translate_map": {APP_SCHEMA: schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with factory() as session:
            async with session.begin():
                yield session
    monkeypatch.setattr(db, "session_scope", scope)
    monkeypatch.setattr(server, "session_scope", scope)
    from app.mcp_tools import cutover as cutover_module
    monkeypatch.setattr(cutover_module, "session_scope", scope)
    async with engine.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with scope() as session:
            session.add(User(id="u"))
            await session.flush()
            session.add(Thread(id="t", user_id="u"))
            await session.flush()
            session.add(Run(id="r", user_id="u", thread_id="t", status="running",
                            mode="complex", input_json={"goal": "create relation"}))
            session.add(Paper(paper_id="p", title="Acceptance fixture", filename="test.pdf",
                              dedup_key="test-p", file_hash="test-p"))
            session.add(Direction(name="d"))
        yield scope
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()

ARGS = dict(relation_type="BELONGS_TO", source_type="Paper", source_id="p",
            target_type="Direction", target_id="d", reason="original")
CLAIMS = dict(run_id="r", execution_id="r", user_id="u", allowed_tools=["paper_relation_create"])

def meta(call="c"):
    return {"tool_call_id": call, "operation_id": operation_id("r", "r", call)}

async def approve(scope, call="c"):
    await prepare_approval("r", "r", call, "paper_relation_create", ARGS)
    async with scope() as session:
        (await session.get(Run, "r")).status = "waiting_for_approval"
    await decide_approvals("r", {call: "approve"}, "u")

async def test_concurrent_write_replay_and_parameter_binding(database):
    await approve(database)
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta()))
                 for _ in range(4)]
    outputs = [task.result() for task in tasks]
    assert len({output["relation"]["id"] for output in outputs}) == 1
    async with database() as session:
        assert await session.scalar(select(func.count()).select_from(PaperRelation)) == 1
        operation = await session.get(ToolOperation, meta()["operation_id"])
        assert operation.status == "succeeded" and operation.result == outputs[0]
    # Fresh session simulates process-local state loss; durable result remains authoritative.
    assert await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta()) == outputs[0]
    with pytest.raises(ToolFailure) as error:
        await server.execute_tool("paper_relation_create", {**ARGS, "reason": "tampered"}, CLAIMS, meta())
    assert error.value.code == "operation_conflict"
    # Another approved operation for the same business edge returns the original row.
    await approve(database, "c2")
    second = await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta("c2"))
    assert second["relation"] == outputs[0]["relation"]
    async with database() as session:
        assert await session.scalar(select(func.count()).select_from(PaperRelation)) == 1
        assert (await session.scalar(select(PaperRelation))).metadata_json["reason"] == "original"

async def test_rejection_expiration_and_atomic_rollback(database, monkeypatch):
    await prepare_approval("r", "r", "c", "paper_relation_create", ARGS)
    async with database() as session:
        (await session.get(Run, "r")).status = "waiting_for_approval"
    await decide_approvals("r", {"c": "reject"}, "u")
    with pytest.raises(ToolFailure):
        await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta())
    await approve(database, "c2")
    async with database() as session:
        approval = await session.scalar(select(ToolApproval).where(ToolApproval.operation_id == meta("c2")["operation_id"]))
        approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(ToolFailure) as error:
        await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta("c2"))
    assert error.value.code == "approval_expired"
    await approve(database, "c3")
    def fail_output(*args):
        raise ToolFailure("result_too_large", "forced post-write failure")
    monkeypatch.setattr(server, "checked_output", fail_output)
    with pytest.raises(ToolFailure):
        await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta("c3"))
    async with database() as session:
        assert await session.scalar(select(func.count()).select_from(PaperRelation)) == 0
        assert (await session.get(ToolOperation, meta("c3")["operation_id"])).status == "pending"

async def test_cutover_persists_and_blocks_old_execution(database, monkeypatch):
    from app.config import settings
    from app.mcp_tools.cutover import cutover
    from app.repositories.tool_operations import require_run
    monkeypatch.setattr(settings, "accept_new_runs", False)
    assert await cutover(workers_stopped=True) == 1
    assert await cutover(workers_stopped=True) == 0
    async with database() as session:
        run = await session.get(Run, "r")
        assert run.status == "interrupted" and run.state_json["mcp_cutover_requires_restart"]
        with pytest.raises(ToolFailure):
            await require_run(session, "r")
