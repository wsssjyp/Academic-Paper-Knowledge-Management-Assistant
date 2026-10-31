"""Postgres coordinated instance ownership and complete-task execution leases."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import time
import re
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import text, select

from app.agent.resources import agent_resources
from app.config import settings
from app.db import engine, session_factory
from app.models.orm import Run
from .backend import OpenSandboxBackend


class SandboxUnavailable(RuntimeError):
    pass


_task: ContextVar[dict | None] = ContextVar("sandbox_task", default=None)
_NAMESPACE = ("sandbox", "control")


class SandboxProxy(OpenSandboxBackend):
    """Stable logical identity, no SDK object in checkpoint state."""
    def __init__(self, manager, context):
        self.manager = manager
        self.context = context

    @property
    def id(self):
        return f"workspace:{self.context.user_id}:{self.context.project_id}"

    async def _backend(self):
        state = _task.get()
        if not state or state["identity"] != (self.context.user_id, self.context.project_id, self.context.run_id):
            raise SandboxUnavailable("Sandbox call requires an active authorized task")
        if state.get("quarantined"):
            raise SandboxUnavailable("Ambiguous execution quarantined; command will not be replayed")
        self.manager._gate(self.context)
        if time.monotonic() >= state["deadline"]:
            raise SandboxUnavailable("Sandbox task execution budget exhausted")
        # Resolve mapping for every invocation. Never rebuild inside a task.
        item = await self.manager.resources.store.aget(_NAMESPACE, "instances")
        entry = (item.value if item else {}).get(state["instance_id"])
        if not entry or entry["user_id"] != self.context.user_id or entry["project_id"] != self.context.project_id:
            raise SandboxUnavailable("Sandbox Store ownership inconsistent")
        info = await state["backend"].sandbox.get_info()
        metadata = info.metadata or {}
        if metadata.get("user_id") != self.context.user_id or metadata.get("project_id") != self.context.project_id:
            raise SandboxUnavailable("Remote sandbox ownership inconsistent")
        return state["backend"]

    async def _invoke(self, name, *args, **kwargs):
        backend = await self._backend()
        state = _task.get()
        operation_id = str(uuid4())
        namespace = ("sandbox", "operations", self.context.user_id, self.context.run_id)
        record = {"operation_id": operation_id, "kind": name, "status": "started",
                  "project_id": self.context.project_id, "instance_id": state["instance_id"]}
        await self.manager.resources.store.aput(namespace, operation_id, record)
        try:
            async with asyncio.timeout(max(.01, state["deadline"] - time.monotonic())):
                result = await getattr(backend, name)(*args, **kwargs)
            record["status"] = "completed"
            await self.manager.resources.store.aput(namespace, operation_id, record)
            return result
        except BaseException:
            state["quarantined"] = True
            record["status"] = "unknown"
            await asyncio.shield(self.manager.resources.store.aput(namespace, operation_id, record))
            # All uncertain mutations close the instance; no retry/replay.
            raise

    async def aexecute(self, command, *, timeout=None):
        return await self._invoke("aexecute", command, timeout=timeout)

    async def aupload_files(self, files):
        return await self._invoke("aupload_files", files)

    async def adownload_files(self, paths):
        return await self._invoke("adownload_files", paths)


class SandboxManager:
    def __init__(self, resources=agent_resources, config=settings):
        self.resources, self.config = resources, config

    @property
    def enabled(self):
        return bool(self.config.sandbox_enabled and getattr(self.config, "sandbox_user_enabled", False))

    def user_lock(self, user_id, *, wait=True):
        from .persistent import PersistentSandboxManager
        return PersistentSandboxManager(self.resources, self.config).user_lock(user_id, wait=wait)

    async def status(self, context):
        return {"enabled": False, "state": "disabled", "generation": 0}

    async def prepare(self, context, manifest=None):
        raise SandboxUnavailable("User sandbox execution is disabled")

    async def recycle(self, context):
        raise SandboxUnavailable("User sandbox execution is disabled")

    @staticmethod
    def task_metadata():
        return {}

    def _gate(self, context, *, authorization=True):
        if not self.config.sandbox_enabled:
            raise SandboxUnavailable("Sandbox execution is disabled")
        if getattr(self.config, "sandbox_isolation_profile", "paper-offline-v1") != "paper-offline-v1":
            raise SandboxUnavailable("Unsupported sandbox isolation profile")
        if self.resources.backend != "postgres" or self.resources.store is None:
            raise SandboxUnavailable("Sandbox requires persistent Postgres Store")
        if context.read_only_scope or not context.project_id or (authorization and not context.task_authorized):
            raise SandboxUnavailable("Sandbox requires root task authorization and project binding")

    def proxy(self, context):
        return SandboxProxy(self, context)

    @asynccontextmanager
    async def _registry(self):
        # Dedicated session lock covers Store operations across processes.
        async with engine.connect() as connection:
            await connection.execute(text("SELECT pg_advisory_lock(hashtextextended('sandbox:capacity', 0))"))
            try:
                item = await self.resources.store.aget(_NAMESPACE, "instances")
                registry = dict(item.value) if item else {}
                yield registry
                await self.resources.store.aput(_NAMESPACE, "instances", registry)
            finally:
                await connection.execute(text("SELECT pg_advisory_unlock(hashtextextended('sandbox:capacity', 0))"))

    def _connection(self):
        from opensandbox.config import ConnectionConfig
        from opensandbox.transport import RetryPolicy
        url = urlsplit(self.config.sandbox_api_url)
        if url.scheme not in {"http", "https"} or not url.netloc or url.path not in {"", "/"}:
            raise SandboxUnavailable("Sandbox API URL must identify the management origin")
        return ConnectionConfig(domain=url.netloc, protocol=url.scheme,
                                api_key=self.config.sandbox_api_key,
                                use_server_proxy=getattr(self.config, "sandbox_use_server_proxy", False),
                                retry_policy=RetryPolicy.disabled())

    def _manifest(self, context, manifest):
        if manifest.get("user_id") != context.user_id or str(manifest.get("project_id")) != str(context.project_id):
            raise SandboxUnavailable("Workspace manifest ownership inconsistent")
        root = Path(self.config.sandbox_storage_root).resolve()
        paths = {}
        for name in ("inputs", "formal", "candidate"):
            path = Path(manifest[f"{name}_dir"]).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_dir():
                raise SandboxUnavailable("Workspace mount outside persistent storage")
            paths[name] = path
        for skill in manifest.get("skills", []):
            namespace, name = skill["namespace"], skill["name"]
            if namespace not in {"builtin", "user"} or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name):
                raise SandboxUnavailable("Invalid skill mount identity")
            path = Path(skill["directory"]).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_dir():
                raise SandboxUnavailable("Skill mount outside persistent storage")
            key = f"skills/{namespace}/{name}"
            if key in paths:
                raise SandboxUnavailable("Duplicate skill mount")
            paths[key] = path
        # No whole-user or whole-project mounts, and no overlapping RW/RO trees.
        for left in paths:
            for right in paths:
                if left != right and paths[left].is_relative_to(paths[right]):
                    raise SandboxUnavailable("Workspace mount directories overlap")
        return paths, hashlib.sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()

    async def _destroy(self, instance_id, registry):
        from opensandbox.manager import SandboxManager as RemoteManager
        from opensandbox.exceptions import SandboxApiException
        backend = await RemoteManager.create(connection_config=self._connection())
        try:
            try:
                info = await backend.get_sandbox_info(instance_id)
                metadata = info.metadata or {}
                entry = registry[instance_id]
                if metadata.get("user_id") != entry["user_id"] or metadata.get("project_id") != entry["project_id"]:
                    raise SandboxUnavailable("Remote ownership inconsistent during cleanup")
                await backend.kill_sandbox(instance_id)
            except SandboxApiException as exc:
                if exc.status_code != 404:
                    raise
        finally:
            await backend.close()
        registry.pop(instance_id, None)

    async def _reap_active(self, instance_id, entry, registry):
        """Only explicit remote absence or a terminal owned Run frees capacity."""
        from opensandbox.manager import SandboxManager as RemoteManager
        from opensandbox.exceptions import SandboxApiException
        remote = await RemoteManager.create(connection_config=self._connection())
        try:
            try:
                info = await remote.get_sandbox_info(instance_id)
            except SandboxApiException as exc:
                if exc.status_code == 404:
                    registry.pop(instance_id, None)
                    return
                raise
            metadata = info.metadata or {}
            if metadata.get("user_id") != entry["user_id"] or metadata.get("project_id") != entry["project_id"]:
                raise SandboxUnavailable("Active sandbox remote ownership inconsistent")
        finally:
            await remote.close()
        if not entry.get("run_id"):
            return
        async with session_factory() as session:
            status = await session.scalar(select(Run.status).where(
                Run.id == entry["run_id"], Run.user_id == entry["user_id"]))
        if status in {"completed", "succeeded", "cancelled", "failed", "interrupted"}:
            await self._destroy(instance_id, registry)

    async def _prepare(self, context, manifest, *, warm=False, sink=None):
        from opensandbox import Sandbox
        from opensandbox.models.sandboxes import Host, Volume, NetworkPolicy
        paths, digest = self._manifest(context, manifest)
        while True:
            if not warm:
                async with session_factory() as session:
                    status = await session.scalar(select(Run.status).where(
                        Run.id == context.run_id, Run.user_id == context.user_id))
                if status is None or status in {"cancelled", "failed"}:
                    raise SandboxUnavailable("Sandbox preparation cancelled")
            async with self._registry() as registry:
                now = time.time()
                for key, entry in list(registry.items()):
                    if entry["state"] == "active":
                        await self._reap_active(key, entry, registry)
                        if key not in registry:
                            continue
                    if entry["state"] == "quarantined":
                        raise SandboxUnavailable("Unconfirmed instance cleanup blocks capacity; reconcile first")
                    if entry["state"] == "warm" and (now - entry["last_used"] > min(900, self.config.sandbox_idle_seconds)
                                                     or entry["user_id"] == context.user_id and entry["manifest"] != digest):
                        await self._destroy(key, registry)
                for key, entry in registry.items():
                    if entry["state"] == "warm" and entry["user_id"] == context.user_id and entry["manifest"] == digest:
                        sandbox = await Sandbox.connect(key, connection_config=self._connection())
                        await sandbox.renew(timedelta(seconds=min(900, self.config.sandbox_idle_seconds) if warm else 660))
                        entry.update(state="warm" if warm else "active", last_used=now, run_id=context.run_id)
                        return sandbox
                if warm and any(e["state"] == "warm" for e in registry.values()):
                    return None
                if len(registry) >= min(2, self.config.sandbox_max_instances):
                    idle = next((key for key, e in registry.items() if e["state"] == "warm"), None)
                    if idle:
                        await self._destroy(idle, registry)
                if len(registry) < min(2, self.config.sandbox_max_instances):
                    op = str(uuid4())
                    # Persist reservation BEFORE the nontransactional create RPC.
                    registry[op] = {"state": "quarantined", "operation_id": op,
                                    "user_id": context.user_id, "project_id": context.project_id,
                                    "last_used": now, "manifest": digest, "run_id": context.run_id}
                    await self.resources.store.aput(_NAMESPACE, "instances", registry)
                    sandbox = await Sandbox.create(self.config.sandbox_image,
                        timeout=timedelta(seconds=min(900, self.config.sandbox_idle_seconds) if warm else 660),
                        resource={"cpu": "1", "memory": "2Gi"},
                        network_policy=NetworkPolicy(default_action="deny", egress=[]),
                        metadata={"user_id": context.user_id, "project_id": context.project_id,
                                  "operation_id": op, "isolation": "paper-offline-v1"},
                        volumes=[Volume(name=("skill-" + name[7:].replace("/", "-")) if name.startswith("skills/") else name,
                                        host=Host(path=str(path)),
                                        mount_path=f"/workspace/{name}", read_only=name != "candidate")
                                 for name, path in paths.items()], connection_config=self._connection())
                    backend = OpenSandboxBackend(sandbox, self.config.sandbox_command_timeout_seconds)
                    try:
                        probe = await backend._call({"op": "probe"})
                        if probe.exit_code != 0 or probe.output.strip() != "paper-offline-v1":
                            raise SandboxUnavailable("Required kernel isolation profile unavailable")
                    except BaseException:
                        await sandbox.kill()
                        await sandbox.close()
                        registry.pop(op)
                        await self.resources.store.aput(_NAMESPACE, "instances", registry)
                        raise
                    entry = registry.pop(op)
                    entry.update(state="warm" if warm else "active", run_id=context.run_id)
                    registry[str(sandbox.id)] = entry
                    return sandbox
            if warm:
                return None
            if sink:
                await sink("sandbox.queued", {"project_id": context.project_id})
            await asyncio.sleep(1)

    async def prewarm(self, context, manifest):
        from app.workspaces.service import user_execution_lock
        self._gate(context, authorization=False)
        async with user_execution_lock(context.user_id):
            sandbox = await self._prepare(context, manifest, warm=True)
            if sandbox:
                await sandbox.close()

    async def reconcile_user(self, context):
        """Explicit user recovery; never clear ambiguous absence or running Runs."""
        from app.workspaces.service import user_execution_lock
        from opensandbox.manager import SandboxManager as RemoteManager
        from opensandbox.models.sandboxes import SandboxFilter
        from opensandbox.exceptions import SandboxApiException
        self._gate(context, authorization=False)
        recovered, retained = [], []
        async with user_execution_lock(context.user_id):
            async with self._registry() as registry:
                remote = await RemoteManager.create(connection_config=self._connection())
                try:
                    for key, entry in list(registry.items()):
                        if entry["user_id"] != context.user_id:
                            continue
                        run_id = entry.get("run_id")
                        if run_id:
                            async with session_factory() as session:
                                status = await session.scalar(select(Run.status).where(
                                    Run.id == run_id, Run.user_id == context.user_id))
                            if status not in {"completed", "succeeded", "cancelled", "failed", "interrupted"}:
                                retained.append(entry["operation_id"])
                                continue
                        if key == entry["operation_id"]:
                            expected = {"operation_id": entry["operation_id"],
                                        "user_id": context.user_id, "project_id": entry["project_id"]}
                            found, page = [], 1
                            while True:
                                result = await remote.list_sandbox_infos(SandboxFilter(
                                    metadata=expected, page=page, page_size=100))
                                for info in result.sandbox_infos:
                                    metadata = info.metadata or {}
                                    if any(metadata.get(name) != value for name, value in expected.items()):
                                        raise SandboxUnavailable("Reconciliation metadata filter inconsistent")
                                    found.append(info.id)
                                if not result.pagination.has_next_page:
                                    break
                                page += 1
                            if not found:
                                # A timed-out create can still complete later. Empty listing
                                # is weaker than an explicit 404 for a known instance ID.
                                retained.append(entry["operation_id"])
                                continue
                            for instance_id in found:
                                try:
                                    await remote.kill_sandbox(instance_id)
                                except SandboxApiException as exc:
                                    if exc.status_code != 404:
                                        raise
                            registry.pop(key)
                        else:
                            await self._destroy(key, registry)
                        recovered.append(entry["operation_id"])
                finally:
                    await remote.close()
        return {"recovered_operation_ids": recovered, "retained_operation_ids": retained}

    @asynccontextmanager
    async def task(self, context, project_manifest, sink=None):
        from app.workspaces.service import user_execution_lock
        self._gate(context)
        async with user_execution_lock(context.user_id):
            budget_namespace = ("sandbox", "budgets", context.user_id)
            saved = await self.resources.store.aget(budget_namespace, context.run_id)
            used = float(saved.value.get("used_seconds", 0)) if saved else 0.0
            remaining = min(600, self.config.sandbox_run_timeout_seconds) - used
            if remaining <= 0:
                raise SandboxUnavailable("Sandbox Run cumulative execution budget exhausted")
            sandbox = await self._prepare(context, project_manifest, sink=sink)
            backend = OpenSandboxBackend(sandbox, self.config.sandbox_command_timeout_seconds)
            started = time.monotonic()
            # Conservative reservation survives process death; normal exit replaces
            # it with observed elapsed execution, excluding queued/approval time.
            state = {"identity": (context.user_id, context.project_id, context.run_id),
                     "instance_id": str(sandbox.id), "backend": backend,
                     "deadline": started + remaining}
            token = _task.set(state)
            owner_task = asyncio.current_task()
            async def monitor_cancellation():
                try:
                    while True:
                        await asyncio.sleep(1)
                        async with session_factory() as session:
                            status = await session.scalar(select(Run.status).where(
                                Run.id == context.run_id, Run.user_id == context.user_id))
                        if status is None or status in {"cancelled", "failed"}:
                            owner_task.cancel()
                            return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    owner_task.cancel()  # DB outage cannot leave offline execution ungoverned.
            monitor = asyncio.create_task(monitor_cancellation())
            try:
                await self.resources.store.aput(budget_namespace, context.run_id,
                    {"used_seconds": used + remaining, "state": "executing"})
                if sink:
                    await sink("sandbox.ready", {"project_id": context.project_id})
                async with asyncio.timeout(max(.01, state["deadline"] - time.monotonic())):
                    yield self.proxy(context)
            finally:
                elapsed = time.monotonic() - started
                monitor.cancel()
                async def cleanup():
                    await asyncio.gather(monitor, return_exceptions=True)
                    cleanup_operation = str(uuid4())
                    cleanup_namespace = ("sandbox", "operations", context.user_id, context.run_id)
                    try:
                        try:
                            async with self._registry() as registry:
                                entry = registry.get(str(sandbox.id))
                                if entry:
                                    entry["state"] = "quarantined"
                                    entry["cleanup_operation_id"] = cleanup_operation
                        except Exception:
                            pass  # Store outage must not suppress remote process cleanup.
                        await sandbox.kill()  # destroy all foreground and detached processes
                        async with self._registry() as registry:
                            registry.pop(str(sandbox.id), None)
                        await self.resources.store.aput(budget_namespace, context.run_id,
                            {"used_seconds": used + elapsed, "state": "paused"})
                        await self.resources.store.aput(cleanup_namespace, cleanup_operation,
                            {"kind": "kill", "status": "completed", "instance_id": str(sandbox.id)})
                    finally:
                        await sandbox.close()
                cleanup_task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    await cleanup_task  # do not release the user lock before cleanup confirms
                    raise
                finally:
                    _task.reset(token)


def _configured_manager():
    if getattr(settings, "sandbox_user_enabled", False):
        from .persistent import PersistentSandboxManager
        return PersistentSandboxManager()
    return SandboxManager()


sandbox_manager = _configured_manager()
