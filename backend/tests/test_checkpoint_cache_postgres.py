"""Opt-in real PostgreSQL 16 + Redis acceptance, never application databases.

CHECKPOINT_CACHE_TEST_POSTGRES_URL and CHECKPOINT_CACHE_TEST_REDIS_URL must
explicitly point at the dedicated loopback compose. Every test owns a random
schema/prefix and deletes only that exact schema and prefix's tracked keys.
"""
import asyncio
from contextlib import AsyncExitStack
import json
import os
import re
import statistics
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from redis.asyncio import Redis
import pytest
import pytest_asyncio

from app.agent.checkpoint_cache import CacheAsideCheckpointSaver
from app.agent.checkpoint_cache.versions import PostgresCheckpointVersions
from test_checkpoint_cache import config, save

POSTGRES_URL = os.environ.get("CHECKPOINT_CACHE_TEST_POSTGRES_URL")
REDIS_URL = os.environ.get("CHECKPOINT_CACHE_TEST_REDIS_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.skipif(
    not POSTGRES_URL or not REDIS_URL,
    reason="Explicit isolated PostgreSQL/Redis URLs unset: real checkpoint cache acceptance NOT executed")]


@pytest.fixture(scope="module")
def event_loop_policy():
    if os.name == "nt":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def guarded_dsn(raw):
    info = conninfo_to_dict(raw)
    if (info.get("host") not in {"localhost", "127.0.0.1", "::1"}
            or info.get("dbname") != "checkpoint_cache_test" or info.get("options")):
        raise ValueError("Use a dedicated loopback checkpoint_cache_test database, without options")
    return raw


@pytest_asyncio.fixture
async def database():
    from urllib.parse import urlsplit
    guarded_dsn(POSTGRES_URL)
    redis_url = urlsplit(REDIS_URL)
    if redis_url.hostname not in {"localhost", "127.0.0.1", "::1"} or redis_url.scheme != "redis":
        raise ValueError("Use an explicit loopback test Redis URL")
    schema = "checkpoint_cache_test_" + uuid4().hex
    prefix = "checkpoint-cache-test:" + uuid4().hex
    async with AsyncExitStack() as stack:
        connection = await stack.enter_async_context(await AsyncConnection.connect(POSTGRES_URL, autocommit=True))
        async with connection.cursor() as cursor:
            await cursor.execute("SELECT current_database(), current_setting('server_version_num')::integer")
            name, version = await cursor.fetchone()
            assert name == "checkpoint_cache_test" and 160000 <= version < 170000
            await cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        async def cleanup_schema():
            assert re.fullmatch(r"checkpoint_cache_test_[a-f0-9]{32}", schema)
            await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        stack.push_async_callback(cleanup_schema)
        dsn = make_conninfo(POSTGRES_URL, options=f"-csearch_path={schema}")
        native = await stack.enter_async_context(AsyncPostgresSaver.from_conn_string(dsn))
        other = await stack.enter_async_context(AsyncPostgresSaver.from_conn_string(dsn))
        await native.setup()
        versions = await PostgresCheckpointVersions.connect(dsn)
        stack.push_async_callback(versions.close)
        assert not await versions.ready()  # startup does not create cache metadata
        await versions.install()
        assert await versions.ready()
        redis = Redis.from_url(REDIS_URL, decode_responses=False)
        stack.push_async_callback(redis.aclose)
        await redis.ping()
        second_versions = await PostgresCheckpointVersions.connect(dsn)
        stack.push_async_callback(second_versions.close)
        assert await second_versions.ready()
        cache = CacheAsideCheckpointSaver(native, versions, redis, key_prefix=prefix)
        second = CacheAsideCheckpointSaver(other, second_versions, redis, key_prefix=prefix)
        db = SimpleNamespace(connection=connection, schema=schema, native=native, other=other,
            versions=versions, second_versions=second_versions, redis=redis, cache=cache,
            second=second, dsn=dsn, prefix=prefix)
        try:
            yield db
        finally:
            # No FLUSHDB and no deletion outside this fixture's UUID prefix.
            keys = [key async for key in redis.scan_iter(match=prefix + ":*")]
            if keys:
                await redis.unlink(*keys)


async def test_real_two_instances_native_write_pending_delete_recreate(database):
    db = database
    old = await save(db.cache, text="old")
    assert (await db.cache.aget_tuple(config())).checkpoint == (await db.native.aget_tuple(config())).checkpoint
    await db.second.aget_tuple(config())
    assert db.second.metrics["hit"] == 1
    before = await db.versions.read("thread", "")
    await db.other.aput_writes(old, [("notes", "done")], "task", "path")
    after = await db.versions.read("thread", "")
    assert before != after
    assert (await db.cache.aget_tuple(old)).pending_writes == [("task", "notes", "done")]
    await save(db.other, old, text="new")
    assert (await db.second.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "new"
    assert (await db.cache.aget_tuple(old)).checkpoint["channel_values"]["messages"][0].content == "old"
    await db.other.adelete_thread("thread")
    assert await db.cache.aget_tuple(config()) is None
    await save(db.other, text="recreated")
    assert (await db.cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "recreated"


async def test_real_racing_old_fill_cannot_poison_next_read(database):
    db = database
    old = await save(db.cache, text="old")
    real_set = db.redis.set

    async def late_set(*args, **kwargs):
        db.redis.set = real_set
        await save(db.other, old, text="new")
        return await real_set(*args, **kwargs)

    db.redis.set = late_set
    await db.cache.aget_tuple(config())
    assert (await db.second.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "new"


async def test_real_triggers_rollback_and_truncate(database):
    db = database
    await save(db.cache)
    await db.cache.aget_tuple(config())
    before = await db.versions.read("thread", "")
    async with await AsyncConnection.connect(db.dsn, autocommit=True) as writer:
        with pytest.raises(RuntimeError, match="rollback"):
            async with writer.transaction():
                await writer.execute("UPDATE checkpoints SET metadata='{}'::jsonb WHERE thread_id='thread'")
                raise RuntimeError("rollback")
    assert before == await db.versions.read("thread", "")
    assert (await db.cache.aget_tuple(config())).metadata["graph_version"] == "agent-state-v1"
    async with await AsyncConnection.connect(db.dsn, autocommit=True) as writer:
        await writer.execute("TRUNCATE checkpoints, checkpoint_blobs, checkpoint_writes")
    assert before != await db.versions.read("thread", "")
    assert await db.cache.aget_tuple(config()) is None


async def test_real_namespace_isolation_and_reinstall_epoch(database):
    db = database
    await save(db.cache, text="parent")
    await save(db.cache, config(namespace="subagent:one"), text="child")
    await db.cache.aget_tuple(config())
    old_revision = await db.versions.read("thread", "")
    await db.versions.install()
    assert old_revision != await db.second_versions.read("thread", "")
    result = await db.second.aget_tuple(config(namespace="subagent:one"))
    assert result.checkpoint["channel_values"]["messages"][0].content == "child"
    assert (await db.cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "parent"


async def test_real_redis_connection_failure_falls_back_to_native(database):
    db = database
    await save(db.cache)
    # Port zero cannot be a service endpoint; do not stop a shared Redis server.
    offline = Redis(host="127.0.0.1", port=0, socket_connect_timeout=0.05, socket_timeout=0.05)
    try:
        fallback = CacheAsideCheckpointSaver(db.native, db.versions, offline, timeout_seconds=0.1)
        result = await fallback.aget_tuple(config())
        assert result == await db.native.aget_tuple(config())
        assert fallback.metrics["redis_error"] >= 1
        assert fallback.metrics["fill"] == 0
        await fallback.aput_writes(result.config, [("notes", "survives-redis-outage")], "task")
        assert (await db.second.aget_tuple(config())).pending_writes == [("task", "notes", "survives-redis-outage")]
    finally:
        await offline.aclose()


async def test_real_runtime_recovery_and_read_only_history(database, monkeypatch):
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    from app.agent.memory.history import HistoryReader
    from app.agent.state import GRAPH_VERSION
    from app.config import settings
    from test_phase20_runtime import Model, final
    db = database
    monkeypatch.setattr(settings, "context_management_enabled", False)
    runtime = AgentRuntime(model=Model(final("first")), tools=ToolRegistry(), checkpointer=db.cache)
    await runtime.invoke(run_id="r1", thread_id="thread", user_id="owner", goal="first")
    reader = HistoryReader(db.cache)
    first = await reader.page("thread", graph_version=GRAPH_VERSION, limit=1)
    # A recovered Runtime in another process-equivalent Saver uses the same DB.
    recovered = AgentRuntime(model=Model(final("second")), tools=ToolRegistry(), checkpointer=db.second)
    await recovered.invoke(run_id="r2", thread_id="thread", user_id="owner", goal="second")
    second_page = await reader.page("thread", graph_version=GRAPH_VERSION, cursor=first["next_cursor"], limit=1)
    assert second_page["checkpoint_id"] == first["checkpoint_id"]
    assert (await db.cache.aget_tuple(config())).checkpoint == (await db.native.aget_tuple(config())).checkpoint
    # Native graph steps invalidate earlier reads. Verify a repeated read of the
    # final, unchanged runtime snapshot rather than assuming every step can hit.
    await db.cache.aget_tuple(config())
    assert db.cache.metrics["hit"] > 0, dict(db.cache.metrics)


async def test_real_interrupted_graph_resumes_without_repeating_tool(database):
    from typing import TypedDict
    from langgraph.graph import StateGraph, START, END
    from langgraph.types import Command, interrupt
    db = database
    calls = []

    class State(TypedDict):
        value: str

    async def tool(state):
        calls.append("tool")
        return {"value": "tool-finished"}

    async def approve(state):
        decision = interrupt({"type": "approval", "value": state["value"]})
        return {"value": decision}

    builder = StateGraph(State)
    builder.add_node("tool", tool)
    builder.add_node("approve", approve)
    builder.add_edge(START, "tool")
    builder.add_edge("tool", "approve")
    builder.add_edge("approve", END)
    first = builder.compile(checkpointer=db.cache)
    result = await first.ainvoke({"value": "start"}, config())
    assert result["__interrupt__"]
    await db.cache.aget_tuple(config())  # warm the interrupted checkpoint
    recovered = builder.compile(checkpointer=db.second)
    assert (await recovered.ainvoke(Command(resume="approved"), config()))["value"] == "approved"
    assert calls == ["tool"]


async def test_real_readiness_and_explicit_installer_cli(database):
    db = database
    async with await AsyncConnection.connect(db.dsn, autocommit=True) as writer:
        await writer.execute("ALTER TABLE checkpoint_writes DISABLE TRIGGER checkpoint_cache_update")
    assert not await db.versions.ready()
    # Only this subprocess sees the fixture's DB and exact search_path.
    env = {**os.environ, "POSTGRES_URL": POSTGRES_URL.replace("postgresql://", "postgresql+asyncpg://", 1),
        "PGOPTIONS": f"-csearch_path={db.schema}", "PYTHONIOENCODING": "utf-8"}
    result = await asyncio.to_thread(subprocess.run,
        [sys.executable, "-m", "app.maintenance.checkpoint_cache", "install"],
        env=env, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")[-2000:]
    assert "installed" in result.stdout.decode("utf-8")
    assert await db.versions.ready()


async def test_real_warm_read_cost_and_write_overhead(database, capsys):
    db = database
    # Small + moderate snapshots; no artificial latency pass/fail threshold.
    for text_size in (1_000, 64_000):
        cfg = config(thread=f"size-{text_size}")
        await save(db.cache, cfg, text="x" * text_size)
        await db.cache.aget_tuple(cfg)
        reads_before = db.cache.metrics["source_read"]
        cached, direct = [], []
        for _ in range(100):
            started = time.perf_counter()
            assert await db.cache.aget_tuple(cfg) is not None
            cached.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            assert await db.native.aget_tuple(cfg) is not None
            direct.append((time.perf_counter() - started) * 1000)
        assert db.cache.metrics["source_read"] == reads_before
        print(json.dumps({"snapshot_text_bytes": text_size,
            "cache_read_p50_ms": statistics.median(cached), "cache_read_p95_ms": sorted(cached)[94],
            "native_read_p50_ms": statistics.median(direct), "native_read_p95_ms": sorted(direct)[94],
            "warm_reads": 100, "warm_full_snapshot_queries": 0}))
    # Compare with native tables without triggers in a separate schema. Same
    # database, same connection settings; no changing installed trigger state.
    baseline_schema = db.schema + "_baseline"
    assert re.fullmatch(r"checkpoint_cache_test_[a-f0-9]{32}_baseline", baseline_schema)
    await db.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(baseline_schema)))
    try:
        baseline_dsn = make_conninfo(POSTGRES_URL, options=f"-csearch_path={baseline_schema}")
        async with AsyncPostgresSaver.from_conn_string(baseline_dsn) as baseline:
            await baseline.setup()
            for label, saver in (("without_triggers", baseline), ("with_triggers", db.native)):
                times = []
                for i in range(30):
                    started = time.perf_counter()
                    await save(saver, config(thread=f"write-{label}-{i}"), text="x" * 1000)
                    times.append((time.perf_counter() - started) * 1000)
                print(json.dumps({"write_mode": label, "write_p50_ms": statistics.median(times),
                    "write_p95_ms": sorted(times)[28]}))
    finally:
        await db.connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(baseline_schema)))
    output = capsys.readouterr().out
    # Explicit output is preserved with pytest -s for the acceptance record.
    print(output)
