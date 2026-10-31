"""Opt-in PostgreSQL 16 acceptance; independent UUID schemas, no app data.

PHASE24_POSTGRES_TEST_URL must name the dedicated loopback acceptance DB.
These tests exercise actual migrations and database locks, not sandbox RPCs.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from test_phase21_postgres import migrate, seed

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE24_POSTGRES_TEST_URL"),
    reason="PHASE24_POSTGRES_TEST_URL unset: real PG acceptance not executed")]


def guarded_url(raw):
    url = make_url(raw)
    if (url.host not in {"localhost", "127.0.0.1", "::1"}
            or url.database != "phase24_acceptance" or url.query
            or url.drivername not in {"postgresql", "postgresql+asyncpg"}):
        raise ValueError("Only dedicated loopback phase24_acceptance database is allowed")
    return url.set(drivername="postgresql+asyncpg")


@pytest_asyncio.fixture
async def database(monkeypatch):
    url = guarded_url(os.environ["PHASE24_POSTGRES_TEST_URL"])
    suffix = uuid4().hex
    schema, graph = "phase24_test_app_" + suffix, "phase24_test_graph_" + suffix
    engine = create_async_engine(url)
    from app.models.orm import APP_SCHEMA
    db = SimpleNamespace(engine=engine, schema=schema, graph_schema=graph,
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
        assert await connection.scalar(text("SELECT current_database()")) == "phase24_acceptance"
        assert 160000 <= int(await connection.scalar(text("SHOW server_version_num"))) < 170000
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        await connection.execute(text(f'CREATE SCHEMA "{graph}"'))
    try:
        await migrate(db)
        import app.agent.subagents.durable as durable
        import app.agent.sandbox.persistent as persistent
        monkeypatch.setattr(durable, "session_scope", scope)
        monkeypatch.setattr(persistent, "session_factory", db.sessions)
        monkeypatch.setattr(persistent, "lease_engine", engine)
        yield db
    finally:
        guarded_url(db.url)
        assert re.fullmatch(r"phase24_test_app_[0-9a-f]{32}", schema)
        assert re.fullmatch(r"phase24_test_graph_[0-9a-f]{32}", graph)
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await connection.execute(text(f'DROP SCHEMA "{graph}" CASCADE'))
        await engine.dispose()


async def parent(db):
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent
    tid, (rid,) = await seed(db)
    async with db.scope() as session:
        await transition_run(session, rid, RunEvent.CLAIM, user_id="owner")
    return tid, rid


def record(tid, rid, call, **payload):
    identifier = str(uuid4())
    return dict(id=identifier, parent_run_id=rid, user_id="owner", thread_id=tid,
                tool_call_id=call, checkpoint_ns=f"subagent:{identifier}",
                output_dir=f"/tasks/{rid}/{identifier}/output", payload=payload)


@pytest.mark.asyncio
async def test_migration_unique_user_binding_and_registry_recovery(database):
    from app.models.orm import User
    from app.models.sandbox import UserSandbox
    from app.agent.sandbox.persistent import PersistentSandboxManager
    db = database
    async with db.scope() as session:
        session.add(User(id="owner"))
    manager = object.__new__(PersistentSandboxManager)
    identifier = str(uuid4())
    async with manager._registry() as registry:
        registry["owner"] = dict(logical_id=identifier, generation=2, state="quarantined")
    # New manager/session reads the committed reservation, including unknown state.
    other = object.__new__(PersistentSandboxManager)
    async with other._registry() as registry:
        assert registry["owner"]["generation"] == 2
        assert registry["owner"]["state"] == "quarantined"
    with pytest.raises(IntegrityError):
        async with db.scope() as session:
            session.add(UserSandbox(user_id="owner"))


@pytest.mark.asyncio
async def test_draft_reads_and_concurrent_initialization_while_user_execution_locked(database, monkeypatch):
    from app.models.orm import User
    from app.models.workspace import WorkspaceProject, WorkspaceVersion, WorkspaceDraftRevision
    from app.workspaces import drafts
    from app.workspaces.service import lock_key
    db = database
    monkeypatch.setattr(drafts, "session_scope", db.scope)
    async with db.scope() as session:
        session.add(User(id="draft-owner"))
        await session.flush()
        session.add(WorkspaceProject(id="draft-project", user_id="draft-owner", name="Draft test"))
        await session.flush()
        session.add(WorkspaceVersion(id="draft-version", project_id="draft-project", reason="template",
            files={"main.tex": "immutable source"}, assets={}, main_file="main.tex"))
        await session.flush()
        project = await session.get(WorkspaceProject, "draft-project")
        project.current_version_id = "draft-version"
    service = drafts.DraftService()
    # Slow sandbox preparation holds this session lock across network I/O.
    async with db.engine.connect() as connection:
        await connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_key("draft-owner")})
        try:
            async with asyncio.timeout(5):
                first, second = await asyncio.gather(
                    service.get("draft-owner", "draft-project"),
                    service.get("draft-owner", "draft-project"))
                again = await service.get("draft-owner", "draft-project")
            assert first["revision_id"] == second["revision_id"] == again["revision_id"]
            assert again["files"] == {"main.tex": "immutable source"}
            async with db.scope() as session:
                rows = (await session.scalars(select(WorkspaceDraftRevision).where(
                    WorkspaceDraftRevision.project_id == "draft-project"))).all()
                assert len(rows) == 1
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key("draft-owner")})


CHILD = r'''
import asyncio, os, sys
from app.agent.sandbox.persistent import PersistentSandboxManager
async def main():
    manager = object.__new__(PersistentSandboxManager)
    kind = sys.argv[1]
    cm = manager._registry() if kind == "capacity" else getattr(manager, kind + "_lock")("acceptance-lock-user")
    async with cm:
        print("LOCKED", flush=True)
        await asyncio.to_thread(sys.stdin.readline)
asyncio.run(main())
'''


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["capacity", "user", "command"])
async def test_real_cross_process_advisory_locks(database, kind):
    from app.agent.sandbox.persistent import PersistentSandboxManager, SandboxBusy
    db = database
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", CHILD, kind,
        cwd=str(Path(__file__).parents[1]), env={**os.environ, "POSTGRES_URL": db.url,
            "POSTGRES_SCHEMA": db.schema, "LANGGRAPH_SCHEMA": db.graph_schema},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    pending = None
    try:
        ready = await asyncio.wait_for(process.stdout.readline(), 30)
        assert ready.strip() == b"LOCKED", (await process.stderr.read()).decode(errors="replace")
        manager = object.__new__(PersistentSandboxManager)
        if kind == "user":
            with pytest.raises(SandboxBusy):
                async with manager.user_lock("acceptance-lock-user", wait=False):
                    pytest.fail("Cross-process user lock was bypassed")
        entered = asyncio.Event()
        async def contender():
            cm = manager._registry() if kind == "capacity" else getattr(manager, kind + "_lock")("acceptance-lock-user")
            async with cm:
                entered.set()
        pending = asyncio.create_task(contender())
        await asyncio.sleep(.2)
        assert not entered.is_set()
        process.stdin.write(b"release\n")
        await process.stdin.drain()
        await asyncio.wait_for(pending, 10)
        assert entered.is_set()
        assert await asyncio.wait_for(process.wait(), 10) == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if pending and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_subtask_dispatch_identity_and_concurrent_two_slots(database):
    from app.agent.subagents.durable import SQLSubtaskRepository
    db = database
    tid, rid = await parent(db)
    repo = SQLSubtaskRepository()
    first = record(tid, rid, "same", query="original")
    results = await asyncio.gather(*(repo.create(first) for _ in range(4)))
    assert {row["id"] for row in results} == {first["id"]}
    with pytest.raises(ValueError, match="different arguments"):
        await repo.create({**first, "payload": {"query": "changed"}})
    records = [first] + [record(tid, rid, str(i)) for i in range(4)]
    for item in records[1:]:
        await repo.create(item)
    claimed = await asyncio.gather(*(repo.claim(item["id"]) for item in records))
    active = [row for row in claimed if row]
    assert len(active) == 2
    assert len([row for row in await repo.list(rid) if row["status"] == "running"]) == 2
    assert await repo.finish(active[0]["id"], active[0]["lease_token"], "completed", {"ok": True})
    waiting = next(row for row in await repo.list(rid) if row["status"] == "queued")
    assert await repo.claim(waiting["id"])


@pytest.mark.asyncio
async def test_expired_readonly_lease_is_fenced_and_mutation_is_never_replayed(database):
    from app.agent.subagents.durable import SQLSubtaskRepository, now
    from app.models.subtask import AgentSubtask
    db = database
    tid, rid = await parent(db)
    repo = SQLSubtaskRepository()
    read, write = record(tid, rid, "read"), record(tid, rid, "write", may_mutate=True)
    for item in (read, write):
        await repo.create(item)
    old_read, old_write = await repo.claim(read["id"]), await repo.claim(write["id"])
    async with db.scope() as session:
        for item in (read, write):
            (await session.get(AgentSubtask, item["id"])).lease_until = now() - timedelta(seconds=1)
    assert not await repo.heartbeat(read["id"], old_read["lease_token"])
    new_read = await repo.claim(read["id"])
    assert new_read["lease_token"] != old_read["lease_token"] and new_read["attempts"] == 2
    assert not await repo.finish(read["id"], old_read["lease_token"], "completed", {})
    assert await repo.claim(write["id"]) is None
    assert await repo.claim(write["id"]) is None
    saved = next(row for row in await repo.list(rid) if row["id"] == write["id"])
    assert saved["status"] == "unknown" and saved["attempts"] == 1
    assert not await repo.finish(write["id"], old_write["lease_token"], "completed", {})


@pytest.mark.asyncio
async def test_parent_cancel_prevents_claim_heartbeat_and_publication(database):
    from app.agent.subagents.durable import SQLSubtaskRepository
    from app.agent.state.lifecycle import transition_run
    from app.agent.state.definitions import RunEvent
    db = database
    tid, rid = await parent(db)
    repo = SQLSubtaskRepository()
    active, queued = record(tid, rid, "active"), record(tid, rid, "queued")
    for item in (active, queued):
        await repo.create(item)
    lease = await repo.claim(active["id"])
    async with db.scope() as session:
        await transition_run(session, rid, RunEvent.CANCEL, user_id="owner")
    assert not await repo.heartbeat(active["id"], lease["lease_token"])
    assert not await repo.finish(active["id"], lease["lease_token"], "completed", {"unsafe": True})
    assert await repo.claim(queued["id"]) is None
    assert {row["status"] for row in await repo.list(rid)} == {"cancelled"}


MEMORY_CHILD = r'''
import asyncio, os
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from fastapi import HTTPException
from psycopg.conninfo import make_conninfo
from langgraph.store.postgres.aio import AsyncPostgresStore
from app.db import session_scope, engine, lease_engine
from app.models.orm import User
from app.agent.memory.updates import NotesService
async def main():
    async with session_scope() as session:
        session.add(User(id="memory-cas-owner"))
    dsn = make_conninfo(os.environ["POSTGRES_URL"].replace("postgresql+asyncpg://", "postgresql://", 1),
        options="-csearch_path=" + os.environ["LANGGRAPH_SCHEMA"])
    async with AsyncPostgresStore.from_conn_string(dsn) as store:
        await store.setup()
        service = NotesService()
        service.bind_store(store)
        original = await service.get("memory-cas-owner")
        async def edit(content):
            try:
                return await service.edit("memory-cas-owner", None,
                    base_revision=original["revision"], content="## 项目总览\n\n" + content)
            except HTTPException as exc:
                assert exc.status_code == 409
                return "conflict"
        results = await asyncio.gather(edit("first writer"), edit("second writer"))
        assert sum(result == "conflict" for result in results) == 1
        committed = next(result for result in results if result != "conflict")
        recovered = await NotesServiceWithStore(store).get("memory-cas-owner")
        assert recovered["revision"] == original["revision"] + 1 == committed["revision"]
        assert recovered["content_hash"] == committed["content_hash"]
        router = service.router("other-user")
        async with session_scope() as session:
            assert await router.read("/memories/achievement.md", session) is None
        print("CAS_CONFLICT_AND_RECOVERY_PASSED", flush=True)
    await engine.dispose()
    await lease_engine.dispose()
def NotesServiceWithStore(store):
    service = NotesService()
    service.bind_store(store)
    return service
asyncio.run(main())
'''


@pytest.mark.asyncio
async def test_real_postgres_memory_store_cas_and_recovery(database):
    db = database
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", MEMORY_CHILD,
        cwd=str(Path(__file__).parents[1]), env={**os.environ, "POSTGRES_URL": db.url,
            "POSTGRES_SCHEMA": db.schema, "LANGGRAPH_SCHEMA": db.graph_schema},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 90)
        assert process.returncode == 0, stderr.decode(errors="replace")[-5000:]
        assert b"CAS_CONFLICT_AND_RECOVERY_PASSED" in stdout
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
