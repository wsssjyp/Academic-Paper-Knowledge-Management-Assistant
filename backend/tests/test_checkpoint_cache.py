"""Deterministic race/failure tests; these do not claim real database acceptance."""
import asyncio
from copy import deepcopy
import base64
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError
import pytest

from app.agent.checkpoint_cache import CacheAsideCheckpointSaver
from app.agent.checkpoint_cache.versions import Revision

pytestmark = pytest.mark.asyncio


def config(thread="thread", namespace="", checkpoint_id=None):
    values = {"thread_id": thread, "checkpoint_ns": namespace}
    if checkpoint_id:
        values["checkpoint_id"] = checkpoint_id
    return {"configurable": values}


class Versions:
    identity = "isolated-db-schema-identity"

    def __init__(self):
        self.revisions = {}
        self.error = None

    async def read(self, thread, namespace):
        if self.error:
            raise self.error
        return Revision("generation", self.revisions.get((thread, namespace), 0))

    def bump(self, cfg):
        values = cfg["configurable"]
        key = (values["thread_id"], values.get("checkpoint_ns", ""))
        self.revisions[key] = self.revisions.get(key, 0) + 1


class Source(InMemorySaver):
    def __init__(self, versions):
        super().__init__()
        self.versions = versions
        self.reads = 0
        self.after_read = None

    async def aget_tuple(self, cfg):
        self.reads += 1
        result = deepcopy(await super().aget_tuple(cfg))
        if self.after_read:
            await self.after_read()
        return result

    async def aput(self, cfg, checkpoint, metadata, new_versions):
        result = await super().aput(cfg, checkpoint, metadata, new_versions)
        self.versions.bump(cfg)
        return result

    async def aput_writes(self, cfg, writes, task_id, task_path=""):
        await super().aput_writes(cfg, writes, task_id, task_path)
        self.versions.bump(cfg)

    async def adelete_thread(self, thread):
        await super().adelete_thread(thread)
        for key in list(self.versions.revisions):
            if key[0] == thread:
                self.versions.bump(config(*key))


class Redis:
    def __init__(self):
        self.data = {}
        self.ttls = []
        self.error = None
        self.before_set = None
        self.before_get = None

    async def get(self, key):
        if self.error:
            raise self.error
        if self.before_get:
            await self.before_get()
        return self.data.get(key)

    async def set(self, key, value, *, px):
        if self.error:
            raise self.error
        if self.before_set:
            await self.before_set()
        self.data[key] = value
        self.ttls.append(px)
        return True


@pytest.fixture
def cache():
    versions, redis = Versions(), Redis()
    source = Source(versions)
    return CacheAsideCheckpointSaver(source, versions, redis)


async def save(saver, cfg=None, *, text="hello"):
    cfg = cfg or config()
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"messages": [HumanMessage(id="human", content=text),
        AIMessage(id="ai", content="", tool_calls=[{"name": "lookup", "args": {}, "id": "call"}]),
        ToolMessage(content="result", tool_call_id="call", id="tool")], "control": {"run_id": "r1"}}
    checkpoint["channel_versions"] = {"messages": checkpoint["id"], "control": checkpoint["id"]}
    return await saver.aput(cfg, checkpoint, {"graph_version": "agent-state-v1"}, checkpoint["channel_versions"])


async def test_round_trip_is_independent_and_warm_reads_skip_full_source(cache):
    cfg = await save(cache)
    await cache.aput_writes(cfg, [("notes", {"complete": True})], "task", "path")
    expected = await cache.saver.aget_tuple(config())
    first = await cache.aget_tuple(config())
    reads = cache.saver.reads
    for _ in range(100):
        assert await cache.aget_tuple(config()) == expected
    assert cache.saver.reads == reads
    assert cache.metrics["hit"] == 100
    assert all(270_000 <= ttl <= 330_000 for ttl in cache.redis.ttls)
    first.checkpoint["channel_values"]["messages"][0].content = "caller changed it"
    assert (await cache.aget_tuple(config())).checkpoint == expected.checkpoint


async def test_native_writes_latest_and_specific_ids_invalidate(cache):
    old = await save(cache, text="old")
    await cache.aget_tuple(config())
    await cache.aget_tuple(old)
    await save(cache.saver, old, text="new")  # bypass adapter, like an older worker
    latest = await cache.aget_tuple(config())
    assert latest.checkpoint["channel_values"]["messages"][0].content == "new"
    assert (await cache.aget_tuple(old)).checkpoint["channel_values"]["messages"][0].content == "old"
    assert latest.parent_config == old


async def test_pending_writes_change_under_same_checkpoint_id(cache):
    cfg = await save(cache)
    assert not (await cache.aget_tuple(cfg)).pending_writes
    await cache.aput_writes(cfg, [("notes", "finished")], "task", "a")
    result = await cache.aget_tuple(cfg)
    assert result.config == cfg
    assert result.pending_writes == [("task", "notes", "finished")]


async def test_write_between_native_read_and_version_recheck_retries(cache):
    old = await save(cache)

    async def mutate():
        cache.saver.after_read = None
        await save(cache.saver, old, text="new")

    cache.saver.after_read = mutate
    result = await cache.aget_tuple(config())
    assert result.checkpoint["channel_values"]["messages"][0].content == "new"
    assert cache.metrics["version_conflict"] == 1
    assert len(cache.redis.data) == 1


async def test_late_old_fill_cannot_poison_new_revision(cache):
    old = await save(cache, text="old")

    async def mutate():
        cache.redis.before_set = None
        await save(cache.saver, old, text="new")

    cache.redis.before_set = mutate
    assert (await cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "old"
    assert (await cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "new"
    assert cache.metrics["hit"] == 0


async def test_continuous_writes_have_bounded_retries(cache):
    await save(cache)

    async def mutate():
        cache.versions.bump(config())

    cache.saver.after_read = mutate
    assert await cache.aget_tuple(config()) is not None
    assert cache.saver.reads == 3
    assert cache.metrics["version_conflict"] == 2
    assert not cache.redis.data


async def test_missing_expiry_deletion_and_recreation(cache):
    assert await cache.aget_tuple(config()) is None
    assert not cache.redis.data
    await save(cache)
    await cache.aget_tuple(config())
    cache.redis.data.clear()  # Redis expiry/eviction
    await cache.aget_tuple(config())
    assert cache.metrics["miss"] == 3
    await cache.adelete_thread("thread")
    assert await cache.aget_tuple(config()) is None
    await save(cache, text="recreated")
    assert (await cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "recreated"


async def test_namespace_and_database_identity_isolation(cache):
    from app.agent.subagents.checkpoints import NamespaceSaver
    child = NamespaceSaver(cache, "subagent:child")
    await save(cache, text="parent")
    await save(child, text="child")
    assert (await cache.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "parent"
    assert (await child.aget_tuple(config())).checkpoint["channel_values"]["messages"][0].content == "child"
    await cache.aget_tuple(config())
    revision = await cache.versions.read("thread", "")
    old_key = cache._key(config(), revision)
    cache.versions.identity = "another-db"
    assert cache._key(config(), revision) != old_key


@pytest.mark.parametrize("failure", [ConnectionError("offline"), TimeoutError("timeout")])
async def test_redis_failure_reads_and_writes_still_use_postgres(cache, failure):
    cache.redis.error = failure
    await save(cache)
    assert await cache.aget_tuple(config()) is not None
    await cache.aput_writes(await save(cache), [("notes", "yes")], "task")
    assert cache.metrics["redis_error"] == 2


async def test_redis_timeout_is_bounded(cache):
    await save(cache)
    cache.timeout_seconds = 0.01
    cache.redis.before_get = lambda: asyncio.sleep(30)
    async with asyncio.timeout(1):
        assert await cache.aget_tuple(config()) is not None
    assert cache.metrics["redis_error"] == 1


async def test_pg_failure_never_serves_warm_cache(cache):
    await save(cache)
    await cache.aget_tuple(config())
    cache.versions.error = ConnectionError("primary unavailable")
    with pytest.raises(ConnectionError):
        await cache.aget_tuple(config())
    assert cache.metrics["hit"] == 0


async def test_corruption_and_oversize_fall_back(cache):
    await save(cache)
    await cache.aget_tuple(config())
    key = next(iter(cache.redis.data))
    cache.redis.data[key] = b"invalid JSON"
    assert await cache.aget_tuple(config()) is not None
    assert cache.metrics["invalid_entry"] == 1
    cache.redis.data.clear()
    cache.max_entry_bytes = 10
    assert await cache.aget_tuple(config()) is not None
    assert cache.metrics["oversized_skip"] == 1
    assert not cache.redis.data


async def test_unserializable_and_pickle_are_never_cached(cache):
    await save(cache)
    cache.serde = SimpleNamespace(dumps_typed=lambda value: ("pickle", b"bad"))
    assert await cache.aget_tuple(config()) is not None
    assert cache.metrics["serialization_skip"] == 1
    assert not cache.redis.data


@pytest.mark.parametrize("damage", ["identity", "checksum", "format", "pickle"])
async def test_invalid_envelope_never_returns_wrong_checkpoint(cache, damage):
    await save(cache)
    await cache.aget_tuple(config())
    key = next(iter(cache.redis.data))
    header = json.loads(cache.redis.data[key])
    if damage == "identity":
        parts = list(await cache.saver.aget_tuple(config()))
        parts[0]["configurable"]["thread_id"] = "another-owner"
        kind, payload = cache.serde.dumps_typed(parts)
        header.update(type=kind, payload=base64.b64encode(payload).decode(), sha256=hashlib.sha256(payload).hexdigest())
    elif damage == "checksum":
        header["sha256"] = "bad"
    elif damage == "format":
        header["v"] = 999
    else:
        header["type"] = "pickle"
    cache.redis.data[key] = json.dumps(header).encode()
    assert (await cache.aget_tuple(config())).config["configurable"]["thread_id"] == "thread"
    assert cache.metrics["invalid_entry"] == 1


async def test_cancellation_propagates(cache):
    await save(cache)
    cache.redis.error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await cache.aget_tuple(config())


async def test_history_listing_is_native_and_writes_do_not_fill(cache):
    cfg = await save(cache)
    await cache.aput_writes(cfg, [("notes", "done")], "task")
    assert not cache.redis.data
    assert len([entry async for entry in cache.alist(config(), limit=10)]) == 1
    assert cache.config_specs == cache.saver.config_specs
    cache.saver.get_next_version = Mock(return_value="next-version")
    assert cache.get_next_version(None, None) == "next-version"
    cache.saver.get_next_version.assert_called_once_with(None, None)


async def test_read_cache_defaults_and_config_validation():
    from app.config import Settings
    settings = Settings(_env_file=None)
    assert not settings.checkpoint_cache_enabled
    for field, value in [("checkpoint_cache_ttl_seconds", 0), ("checkpoint_cache_timeout_seconds", float("nan")),
                         ("checkpoint_cache_max_entry_bytes", 0), ("checkpoint_cache_key_prefix", "")]:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: value})


async def test_resources_unready_cache_uses_native_without_install(monkeypatch):
    from app.agent.resources import AgentResources
    from app.agent.checkpoint_cache.versions import PostgresCheckpointVersions
    versions = SimpleNamespace(ready=AsyncMock(return_value=False), close=AsyncMock())
    monkeypatch.setattr(PostgresCheckpointVersions, "connect", AsyncMock(return_value=versions))
    resources = AgentResources()
    native = InMemorySaver()
    assert await resources._with_checkpoint_cache(native) is native
    await resources.close()
    versions.close.assert_awaited_once()


async def test_resources_ready_cache_is_shared_and_closes_clients(monkeypatch):
    from app.agent.resources import AgentResources
    from app.agent.checkpoint_cache.versions import PostgresCheckpointVersions
    from redis.asyncio import Redis as Client
    versions = SimpleNamespace(ready=AsyncMock(return_value=True), close=AsyncMock(), identity="test")
    redis = SimpleNamespace(aclose=AsyncMock())
    monkeypatch.setattr(PostgresCheckpointVersions, "connect", AsyncMock(return_value=versions))
    monkeypatch.setattr(Client, "from_url", lambda *args, **kwargs: redis)
    resources = AgentResources()
    native = InMemorySaver()
    wrapped = await resources._with_checkpoint_cache(native)
    assert isinstance(wrapped, CacheAsideCheckpointSaver) and wrapped.saver is native
    await resources.close()
    versions.close.assert_awaited_once()
    redis.aclose.assert_awaited_once()
