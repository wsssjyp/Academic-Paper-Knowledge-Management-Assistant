"""Persist dynamically delegated graphs under a stable parent-owned namespace."""
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple


class NamespaceSaver(BaseCheckpointSaver):
    """A saver view, not a separate storage backend or an in-memory fallback.

    A top-level compiled graph resets its execution namespace. This view binds
    every read/write to the child's namespace in the original persistent saver.
    """

    def __init__(self, saver, namespace):
        super().__init__(serde=saver.serde)
        self.saver, self.namespace = saver, namespace

    def _remote(self, config):
        values = dict(config.get("configurable", {}))
        suffix = values.get("checkpoint_ns", "")
        values["checkpoint_ns"] = self.namespace + ("|" + suffix if suffix else "")
        return {**config, "configurable": values}

    def _local(self, config):
        if config is None:
            return None
        values = dict(config.get("configurable", {}))
        values["checkpoint_ns"] = values.get("checkpoint_ns", "").removeprefix(self.namespace).lstrip("|")
        return {**config, "configurable": values}

    def _tuple(self, value):
        if value is None:
            return None
        return CheckpointTuple(self._local(value.config), value.checkpoint, value.metadata,
                               self._local(value.parent_config), value.pending_writes)

    async def aget_tuple(self, config):
        return self._tuple(await self.saver.aget_tuple(self._remote(config)))

    async def alist(self, config, *, filter=None, before=None, limit=None):
        if config is None:
            raise ValueError("Child history requires its parent thread identity")
        async for value in self.saver.alist(self._remote(config), filter=filter,
                                           before=self._remote(before) if before else None, limit=limit):
            yield self._tuple(value)

    async def aput(self, config, checkpoint, metadata, new_versions):
        saved = await self.saver.aput(self._remote(config), checkpoint, metadata, new_versions)
        return self._local(saved)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        await self.saver.aput_writes(self._remote(config), writes, task_id, task_path)

    def get_next_version(self, current, channel):
        return self.saver.get_next_version(current, channel)


class FencedNamespaceSaver(NamespaceSaver):
    """A stale worker cannot commit checkpoint writes under a replaced lease."""
    def __init__(self, saver, namespace, validate_lease):
        super().__init__(saver, namespace)
        self.validate_lease = validate_lease

    async def _check(self):
        if not await self.validate_lease():
            raise RuntimeError("Child execution lease is no longer current")

    async def aget_tuple(self, config):
        await self._check()
        return await super().aget_tuple(config)

    async def aput(self, config, checkpoint, metadata, new_versions):
        await self._check()
        return await super().aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        await self._check()
        return await super().aput_writes(config, writes, task_id, task_path)
