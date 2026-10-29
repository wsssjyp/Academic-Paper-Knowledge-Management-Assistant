"""Bounded Cache Aside; no cached read is served without a primary DB revision."""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
import copy
from dataclasses import asdict
import hashlib
import json
import logging
import random
import time

from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, get_checkpoint_id

logger = logging.getLogger(__name__)


class CacheAsideCheckpointSaver(BaseCheckpointSaver):
    """Async reads are cached; every write and uncached interface stays native.

    The database version is a linearization point for hits. Misses are published
    only when the native read is bracketed by equal database versions. Late
    publication under an old revision is harmless: new readers use another key.
    """
    def __init__(self, saver, versions, redis, *, key_prefix="paper-assistant:checkpoint:v1",
                 ttl_seconds=300, timeout_seconds=0.1, max_entry_bytes=4 * 1024 * 1024):
        super().__init__(serde=saver.serde)
        self.saver, self.versions, self.redis = saver, versions, redis
        self.key_prefix = key_prefix
        self.ttl_seconds, self.timeout_seconds = ttl_seconds, timeout_seconds
        self.max_entry_bytes = max_entry_bytes
        self.metrics = Counter()
        self._last_redis_warning = float("-inf")

    @property
    def config_specs(self):
        return self.saver.config_specs

    def _record(self, event, *, elapsed=0, size=0):
        self.metrics[event] += 1
        self.metrics[f"{event}_seconds"] += elapsed
        self.metrics[f"{event}_bytes"] += size
        logger.debug("checkpoint_cache", extra={"cache_event": event, "elapsed_seconds": elapsed, "size_bytes": size})

    def _key(self, config, revision):
        values = config["configurable"]
        scope = json.dumps([self.versions.identity, str(values["thread_id"]),
            values.get("checkpoint_ns", ""), get_checkpoint_id(config), asdict(revision)],
            sort_keys=True, separators=(",", ":"))
        return f"{self.key_prefix}:{hashlib.sha256(scope.encode()).hexdigest()}"

    async def _redis(self, method, *args, **kwargs):
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.timeout_seconds):
                return await getattr(self.redis, method)(*args, **kwargs)
        except Exception as exc:
            # CancelledError is a BaseException and must propagate.
            self._record("redis_error", elapsed=time.monotonic() - started)
            if started - self._last_redis_warning >= 30:
                self._last_redis_warning = started
                logger.warning("Checkpoint cache unavailable; using PostgreSQL", extra={"error_type": type(exc).__name__})
            return None

    def _encode(self, value, key):
        kind, payload = self.serde.dumps_typed(list(value))
        if "pickle" in kind.lower():
            raise ValueError("Checkpoint cache does not permit pickle")
        if len(payload) > self.max_entry_bytes:
            return None
        result = json.dumps({"v": 1, "key": key, "type": kind,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "payload": base64.b64encode(payload).decode("ascii")}, separators=(",", ":")).encode()
        return result if len(result) <= self.max_entry_bytes else None

    def _decode(self, raw, key, config):
        if not isinstance(raw, bytes) or len(raw) > self.max_entry_bytes:
            raise ValueError("Invalid checkpoint cache size/type")
        header = json.loads(raw)
        if header["v"] != 1 or header["key"] != key or "pickle" in header["type"].lower():
            raise ValueError("Incompatible checkpoint cache envelope")
        payload = base64.b64decode(header["payload"], validate=True)
        if hashlib.sha256(payload).hexdigest() != header["sha256"]:
            raise ValueError("Checkpoint cache checksum mismatch")
        parts = self.serde.loads_typed((header["type"], payload))
        if not isinstance(parts, (list, tuple)) or len(parts) != 5:
            raise ValueError("Invalid checkpoint tuple")
        saved_config, checkpoint, metadata, parent, pending = parts
        requested = config["configurable"]
        saved = saved_config["configurable"]
        if (str(saved["thread_id"]) != str(requested["thread_id"])
                or saved.get("checkpoint_ns", "") != requested.get("checkpoint_ns", "")
                or saved["checkpoint_id"] != checkpoint["id"]
                or (get_checkpoint_id(config) and saved["checkpoint_id"] != get_checkpoint_id(config))
                or not isinstance(metadata, dict) or not isinstance(checkpoint.get("channel_values"), dict)):
            raise ValueError("Checkpoint cache identity mismatch")
        if parent is not None:
            ancestor = parent["configurable"]
            if ancestor["thread_id"] != saved["thread_id"] or ancestor.get("checkpoint_ns", "") != saved.get("checkpoint_ns", ""):
                raise ValueError("Checkpoint cache parent mismatch")
        if pending is not None and not isinstance(pending, (list, tuple)):
            raise ValueError("Invalid pending writes")
        if pending is not None and any(not isinstance(write, (list, tuple)) or len(write) != 3
                or not isinstance(write[0], str) or not isinstance(write[1], str) for write in pending):
            raise ValueError("Invalid pending write record")
        return CheckpointTuple(saved_config, checkpoint, metadata, parent,
            [tuple(write) for write in pending] if pending is not None else None)

    async def _source(self, config):
        started = time.monotonic()
        try:
            return await self.saver.aget_tuple(config)
        finally:
            self._record("source_read", elapsed=time.monotonic() - started)

    async def aget_tuple(self, config):
        started = time.monotonic()
        try:
            return await self._read_cached(config)
        finally:
            self._record("read", elapsed=time.monotonic() - started)

    async def _revision(self, thread, namespace):
        started = time.monotonic()
        try:
            return await self.versions.read(thread, namespace)
        finally:
            self._record("version_read", elapsed=time.monotonic() - started)

    async def _read_cached(self, config):
        values = config["configurable"]
        thread, namespace = str(values["thread_id"]), values.get("checkpoint_ns", "")
        # Never catch PG errors here and return cached data in their place.
        for _attempt in range(2):
            revision = await self._revision(thread, namespace)
            key = self._key(config, revision)
            raw = await self._redis("get", key)
            if raw is not None:
                try:
                    result = await asyncio.to_thread(self._decode, raw, key, config)
                except Exception:
                    self._record("invalid_entry")
                else:
                    self._record("hit", size=len(raw))
                    return result
            self._record("miss")
            value = await self._source(config)
            if value is None:
                return None
            after = await self._revision(thread, namespace)
            if revision != after:
                self._record("version_conflict")
                continue
            try:
                encoded = await asyncio.to_thread(self._encode, value, key)
            except Exception:
                self._record("serialization_skip")
                return value
            if encoded is None:
                self._record("oversized_skip")
                return value
            ttl_ms = max(1, int(self.ttl_seconds * 1000 * random.uniform(0.9, 1.1)))
            if await self._redis("set", key, encoded, px=ttl_ms):
                self._record("fill", size=len(encoded))
            else:
                self._record("fill_skip")
            return value
        # Keep native semantics under continuous mutation without an unbounded loop.
        return await self._source(config)

    async def alist(self, config, *, filter=None, before=None, limit=None):
        async for value in self.saver.alist(config, filter=filter, before=before, limit=limit):
            yield value

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await self.saver.aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        return await self.saver.aput_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id):
        return await self.saver.adelete_thread(thread_id)

    async def adelete_for_runs(self, run_ids):
        return await self.saver.adelete_for_runs(run_ids)

    async def acopy_thread(self, source_thread_id, target_thread_id):
        return await self.saver.acopy_thread(source_thread_id, target_thread_id)

    async def aprune(self, thread_ids, *, strategy="keep_latest"):
        return await self.saver.aprune(thread_ids, strategy=strategy)

    async def aget_delta_channel_history(self, *, config, channels):
        return await self.saver.aget_delta_channel_history(config=config, channels=channels)

    def get_tuple(self, config):
        return self.saver.get_tuple(config)

    def list(self, config, *, filter=None, before=None, limit=None):
        return self.saver.list(config, filter=filter, before=before, limit=limit)

    def put(self, config, checkpoint, metadata, new_versions):
        return self.saver.put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        return self.saver.put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id):
        return self.saver.delete_thread(thread_id)

    def delete_for_runs(self, run_ids):
        return self.saver.delete_for_runs(run_ids)

    def copy_thread(self, source_thread_id, target_thread_id):
        return self.saver.copy_thread(source_thread_id, target_thread_id)

    def prune(self, thread_ids, *, strategy="keep_latest"):
        return self.saver.prune(thread_ids, strategy=strategy)

    def get_delta_channel_history(self, *, config, channels):
        return self.saver.get_delta_channel_history(config=config, channels=channels)

    def get_next_version(self, current, channel):
        return self.saver.get_next_version(current, channel)

    def with_allowlist(self, extra_allowlist):
        clone = copy.copy(self)
        clone.saver = self.saver.with_allowlist(extra_allowlist)
        clone.serde = clone.saver.serde
        return clone
