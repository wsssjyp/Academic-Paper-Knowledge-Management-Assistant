"""Opt-in real PostgreSQL 16 transactions, guards, audit and concurrency.

PHASE21_POSTGRES_TEST_URL must explicitly name a loopback phase21 test DB.
Each test owns UUID-named schemas and runs the actual Alembic migrations.
An unset URL means SKIPPED, never successful real-environment acceptance.
This gate does not claim real model/MCP/sandbox/Redis or local data cutover.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE21_POSTGRES_TEST_URL"),
    reason="PHASE21_POSTGRES_TEST_URL unset: real PostgreSQL 16 acceptance NOT executed")]


def guarded_url(raw):
    url = make_url(raw)
    if (url.drivername not in {"postgresql", "postgresql+asyncpg"}
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.database or not re.fullmatch(r"[a-z0-9_]{1,63}", url.database)
            or "phase21" not in url.database or "test" not in url.database
            or "prod" in url.database or url.query):
        raise ValueError("Use only an explicit loopback phase21 test database URL without query overrides")
    return url


async def migrate(db):
    script = "\n".join([
        "import os", "from alembic import command, context", "from alembic.config import Config",
        "original = context.configure", "def configure(*args, **kwargs):",
        "    kwargs['version_table_schema'] = os.environ['POSTGRES_SCHEMA']",
        "    return original(*args, **kwargs)", "context.configure = configure",
        "command.upgrade(Config('alembic.ini'), 'head')",
    ])
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", script,
        cwd=str(Path(__file__).parents[1]), env={**os.environ, "POSTGRES_URL": db.url,
            "POSTGRES_SCHEMA": db.schema, "LANGGRAPH_SCHEMA": db.graph_schema,
            "PYTHONIOENCODING": "utf-8"}, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 90)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise AssertionError("Phase 21 migration exceeded 90 seconds")
    diagnostic = output.decode("utf-8", errors="replace")
    password = make_url(db.url).password
    if password:
        diagnostic = diagnostic.replace(password, "<redacted>")
    assert process.returncode == 0, diagnostic[-6000:]


@pytest_asyncio.fixture
async def database():
    raw = os.environ["PHASE21_POSTGRES_TEST_URL"]
    url = guarded_url(raw).set(drivername="postgresql+asyncpg")
    suffix = uuid4().hex
    schema, graph_schema = f"phase21_test_app_{suffix}", f"phase21_test_graph_{suffix}"
    engine = create_async_engine(url, pool_pre_ping=True)
    from app.models.orm import APP_SCHEMA
    db = SimpleNamespace(engine=engine, schema=schema, graph_schema=graph_schema,
        url=url.render_as_string(hide_password=False))
    db.sessions = async_sessionmaker(engine.execution_options(schema_translate_map={APP_SCHEMA: schema}),
        expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with db.sessions() as session:
            async with session.begin():
                yield session
    db.scope = scope
    async with engine.begin() as connection:
        assert await connection.scalar(text("SELECT current_database()")) == url.database
        version = int(await connection.scalar(text("SHOW server_version_num")))
        assert 160000 <= version < 170000, "Acceptance requires PostgreSQL 16"
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        await connection.execute(text(f'CREATE SCHEMA "{graph_schema}"'))
    try:
        await migrate(db)
        yield db
    finally:
        guarded_url(raw)
        assert re.fullmatch(r"phase21_test_app_[0-9a-f]{32}", schema)
        assert re.fullmatch(r"phase21_test_graph_[0-9a-f]{32}", graph_schema)
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT current_database()")) == url.database
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await connection.execute(text(f'DROP SCHEMA "{graph_schema}" CASCADE'))
        await engine.dispose()


async def seed(db, count=1):
    from app.repositories.conversation import conversation_repository as repository
    async with db.scope() as session:
        thread = await repository.create_thread(session, user_id="owner")
        runs = [await repository.create_run(session, thread_id=thread.id, user_id="owner", goal=f"run-{i}")
            for i in range(count)]
        return thread.id, [run.id for run in runs]


async def persisted(db, run_id):
    from app.models.orm import Event, Run
    async with db.scope() as session:
        run = await session.get(Run, run_id)
        events = list((await session.execute(select(Event).where(Event.run_id == run_id,
            Event.type == "run.lifecycle").order_by(Event.seq))).scalars())
        return run.status, run.lifecycle_revision, [event.payload for event in events]


@pytest.mark.asyncio
async def test_state_and_audit_commit_together_and_repeat_completion_is_idempotent(database):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent, GRAPH_VERSION
    from app.models.orm import Thread
    db = database
    tid, (rid,) = await seed(db)
    async with db.scope() as session:
        assert (await session.get(Thread, tid)).graph_version == GRAPH_VERSION
        await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
        await transition_run(session, rid, RunEvent.COMPLETE, user_id="owner")
        await transition_run(session, rid, RunEvent.COMPLETE, user_id="owner")
    status, revision, audit = await persisted(db, rid)
    assert status == "completed" and revision == 3
    assert [(e["old_status"], e["new_status"], e["trigger"]) for e in audit] == [
        (None, "queued", "create"), ("queued", "running", "claim"), ("running", "completed", "complete")]


@pytest.mark.asyncio
async def test_audit_write_failure_rolls_back_state_and_revision(database, monkeypatch):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent
    from app.repositories.events import event_repository
    db = database
    _, (rid,) = await seed(db)
    async def fail(*args, **kwargs):
        raise RuntimeError("injected audit failure")
    monkeypatch.setattr(event_repository, "append", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        async with db.scope() as session:
            await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
    status, revision, audit = await persisted(db, rid)
    assert status == "queued" and revision == 1 and len(audit) == 1


@pytest.mark.asyncio
async def test_cross_user_and_queue_guards_reject_without_mutation(database):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent, RunTransitionConflict
    db = database
    _, (first, second) = await seed(db, 2)
    for rid, user in ((first, "intruder"), (second, "owner")):
        with pytest.raises(RunTransitionConflict):
            async with db.scope() as session:
                await transition_run(session, rid, RunEvent.CLAIM, user_id=user)
    for rid in (first, second):
        status, revision, events = await persisted(db, rid)
        assert status == "queued" and revision == 1 and len(events) == 1


@pytest.mark.asyncio
async def test_concurrent_same_conversation_claims_respect_queue_and_active_binding(database):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent, RunTransitionConflict
    from app.models.orm import Thread
    db = database
    tid, (first, second) = await seed(db, 2)
    async def claim(rid):
        try:
            async with db.scope() as session:
                await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
            return True
        except RunTransitionConflict:
            return False
    results = await asyncio.gather(claim(first), claim(second))
    assert results == [True, False]
    async with db.scope() as session:
        assert (await session.get(Thread, tid)).active_run_id == first
    assert (await persisted(db, first))[:2] == ("running", 2)
    assert (await persisted(db, second))[:2] == ("queued", 1)


@pytest.mark.asyncio
async def test_completion_wins_over_stale_recovery_snapshot(database):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent, RunTransitionConflict
    from app.models.orm import Run
    db = database
    _, (rid,) = await seed(db)
    async with db.scope() as session:
        await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
    async with db.sessions() as recovery:
        stale = await recovery.get(Run, rid)
        assert stale.status == "running"
        async with db.scope() as completion:
            await transition_run(completion, rid, RunEvent.COMPLETE, user_id="owner")
        with pytest.raises(RunTransitionConflict):
            await transition_run(recovery, rid, RunEvent.REQUEUE, user_id="owner")
        await recovery.rollback()
    assert (await persisted(db, rid))[:2] == ("completed", 3)


@pytest.mark.asyncio
async def test_checkpoint_interrupt_and_unknown_operation_guards_use_authoritative_facts(database):
    from app.agent.state.lifecycle import transition_run, CheckpointObservation
    from app.agent.state.definitions import RunEvent, RunTransitionConflict
    from app.repositories.conversation import conversation_repository as repository
    from app.models.orm import ToolOperation
    db = database
    _, (rid,) = await seed(db)
    async with db.scope() as session:
        await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
        await repository.update_run(session, rid, checkpoint_id="cp", state={"interrupt": {
            "interrupt_id": "interrupt", "type": "clarification"}})
        async def observed(run):
            return CheckpointObservation(rid, "cp", ("interrupt",))
        await transition_run(session, rid, RunEvent.WAIT_INPUT, user_id="owner", observer=observed)
    with pytest.raises(RunTransitionConflict):
        async with db.scope() as session:
            await transition_run(session, rid, RunEvent.RESUME_INPUT, user_id="owner", observer=observed,
                expected_checkpoint_id="wrong", expected_interrupt_id="interrupt")
    async with db.scope() as session:
        session.add(ToolOperation(id=str(uuid4()), run_id=rid, execution_id=rid, call_id="call",
            user_id="owner", tool_name="write", arguments={}, arguments_hash="hash", status="unknown"))
    with pytest.raises(RunTransitionConflict):
        async with db.scope() as session:
            await transition_run(session, rid, RunEvent.RESUME_INPUT, user_id="owner", observer=observed,
                expected_checkpoint_id="cp", expected_interrupt_id="interrupt")
    assert (await persisted(db, rid))[:2] == ("waiting_for_input", 3)
