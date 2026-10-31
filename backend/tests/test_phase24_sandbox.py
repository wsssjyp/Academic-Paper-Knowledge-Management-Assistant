"""Offline lifecycle evidence only: no network, DB, or real sandbox instances."""
import asyncio
import base64
from contextlib import asynccontextmanager
import copy
import json
import shlex
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import UniqueConstraint

from app.agent.sandbox.backend import OpenSandboxBackend
from app.agent.sandbox.manager import SandboxUnavailable, _task
from app.agent.sandbox.persistent import PersistentSandboxManager
from app.models.sandbox import UserSandbox


class Store:
    def __init__(self):
        self.values = {}

    async def aget(self, namespace, key):
        value = self.values.get((namespace, key))
        return SimpleNamespace(value=value) if value is not None else None

    async def aput(self, namespace, key, value):
        self.values[(namespace, key)] = copy.deepcopy(value)


class OfflineManager(PersistentSandboxManager):
    def __init__(self, root):
        config = SimpleNamespace(sandbox_enabled=True, sandbox_user_enabled=True,
            sandbox_storage_root=str(root), sandbox_idle_seconds=900, sandbox_max_instances=2,
            sandbox_command_timeout_seconds=60, sandbox_run_timeout_seconds=600,
            sandbox_isolation_profile="paper-offline-v1", sandbox_image="fake")
        super().__init__(SimpleNamespace(backend="postgres", store=Store()), config)
        self.registry = {}
        self.persisted = []
        self.lock = asyncio.Lock()
        self.command = asyncio.Lock()
        self.user = asyncio.Lock()

    @asynccontextmanager
    async def _registry(self):
        async with self.lock:
            try:
                yield self.registry
            finally:
                await self._persist(self.registry)

    async def _persist(self, registry):
        self.persisted.append(copy.deepcopy(registry))

    async def _check_child(self, state):
        pass  # Durable SQL fencing is exercised separately; this store has no DB.

    async def _require_live_run(self, context):
        pass

    async def _authorize(self, context):
        return {"scope": {}}

    @asynccontextmanager
    async def user_lock(self, user_id, *, wait=True):
        async with self.user:
            yield

    @asynccontextmanager
    async def command_lock(self, user_id):
        async with self.command:
            yield

    def _connection(self):
        return None

    async def _kill(self, entry):
        entry.update(state="absent", instance_id=None, task_group_id=None)


def context(user="alice", run="run-1"):
    return SimpleNamespace(user_id=user, project_id="project-1", run_id=run,
                           read_only_scope=False, task_authorized=True)


@pytest.fixture
def fake_sdk(monkeypatch):
    import opensandbox
    class Sandbox:
        instances = {}
        created = []
        fail_create = False

        def __init__(self, id):
            self.id = id
            self.renew = AsyncMock()
            self.close = AsyncMock()
            async def run(args, opts):
                payload = json.loads(base64.b64decode(shlex.split(args)[-1]))
                output = "paper-offline-v1" if payload["op"] == "probe" else '{"clean": true}'
                return SimpleNamespace(exit_code=0, text=output, logs=SimpleNamespace(stderr=[]), error=None)
            self.commands = SimpleNamespace(run=AsyncMock(side_effect=run))

        @classmethod
        async def create(cls, image, **kwargs):
            cls.created.append(kwargs)
            if cls.fail_create:
                raise TimeoutError("create response lost")
            sandbox = cls("instance-" + str(len(cls.created)))
            cls.instances[sandbox.id] = sandbox
            return sandbox

        @classmethod
        async def connect(cls, id, **kwargs):
            return cls.instances[id]
    monkeypatch.setattr(opensandbox, "Sandbox", Sandbox)
    return Sandbox


def test_unique_user_binding_is_a_database_constraint():
    assert any(isinstance(c, UniqueConstraint) and [col.name for col in c.columns] == ["user_id"]
               for c in UserSandbox.__table__.constraints)


@pytest.mark.asyncio
async def test_disabled_status_has_no_storage_or_sdk_side_effects(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    manager.config.sandbox_user_enabled = False
    assert await manager.status(context()) == {"enabled": False, "state": "disabled", "generation": 0}
    with pytest.raises(SandboxUnavailable, match="disabled"):
        await manager.prepare(context())
    assert not fake_sdk.created and not manager.registry


@pytest.mark.asyncio
async def test_warm_reuse_does_not_extend_idle_or_remote_lease(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    _, first = await manager._prepare_user(context(), None)
    _, second = await manager._prepare_user(context(), None)
    assert first["logical_id"] == second["logical_id"]
    assert first["generation"] == second["generation"] == 1
    assert first["last_activity"] == second["last_activity"]
    assert first["lease_expires_at"] == second["lease_expires_at"]
    assert len(fake_sdk.created) == 1
    fake_sdk.instances[first["instance_id"]].renew.assert_not_awaited()
    assert fake_sdk.created[0]["resource"] == {"cpu": "1", "memory": "1Gi"}


@pytest.mark.asyncio
async def test_unknown_create_is_reserved_and_not_replayed(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    fake_sdk.fail_create = True
    with pytest.raises(TimeoutError):
        await manager._prepare_user(context(), None)
    assert manager.registry["alice"]["state"] == "creating"
    assert manager.persisted[0]["alice"]["state"] == "creating"
    with pytest.raises(SandboxUnavailable, match="unknown"):
        await manager._prepare_user(context(), None)
    assert len(fake_sdk.created) == 1


@pytest.mark.asyncio
async def test_unknown_instances_continue_to_occupy_capacity(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    fake_sdk.fail_create = True
    for user in ("one", "two"):
        with pytest.raises(TimeoutError):
            await manager._prepare_user(context(user), None)
    fake_sdk.fail_create = False
    sandbox, entry = await manager._prepare_user(context("three"), None)
    assert sandbox is None and entry["state"] == "absent"
    assert len(fake_sdk.created) == 2


@pytest.mark.asyncio
async def test_idle_recycle_preserves_identity_and_increments_generation(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    _, first = await manager._prepare_user(context(), None)
    manager.registry["alice"]["last_activity"] -= 901
    assert await manager.reap_idle() == [first["logical_id"]]
    _, replacement = await manager._prepare_user(context(), None)
    assert replacement["logical_id"] == first["logical_id"]
    assert replacement["generation"] == 2
    assert replacement["instance_id"] != first["instance_id"]


def test_generation_and_group_fencing_rejects_stale_worker():
    entry = {"logical_id": "logical", "generation": 2, "instance_id": "new", "task_group_id": "group"}
    for key in entry:
        stale = {**entry, key: "stale"}
        with pytest.raises(SandboxUnavailable, match="Stale"):
            PersistentSandboxManager._fence(entry, stale)


@pytest.mark.asyncio
async def test_unknown_mutation_quarantines_and_never_replays(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    sandbox, entry = await manager._prepare_user(context(), None, active=True)
    backend = SimpleNamespace(aexecute=AsyncMock(side_effect=TimeoutError("result lost")))
    state = {**entry, "identity": ("alice", "project-1", "run-1"), "deadline": float("inf"), "backend": backend}
    token = _task.set(state)
    try:
        proxy = manager.proxy(context())
        with pytest.raises(TimeoutError):
            await proxy.aexecute("touch important")
        with pytest.raises(SandboxUnavailable):
            await proxy.aexecute("touch important")
    finally:
        _task.reset(token)
    assert backend.aexecute.await_count == 1
    assert manager.registry["alice"]["state"] == "quarantined"
    assert next(iter(manager.resources.store.values.values()))["status"] == "unknown"


@pytest.mark.asyncio
async def test_read_retries_once_and_command_serialization(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    _, entry = await manager._prepare_user(context(), None, active=True)
    backend = SimpleNamespace(adownload_files=AsyncMock(side_effect=[TimeoutError(), ["ok"]]))
    token = _task.set({**entry, "identity": ("alice", "project-1", "run-1"), "deadline": float("inf"), "backend": backend})
    try:
        assert await manager.proxy(context()).adownload_files(["/workspace/shared/a"]) == ["ok"]
    finally:
        _task.reset(token)
    assert backend.adownload_files.await_count == 2
    assert manager.registry["alice"]["state"] == "active"


@pytest.mark.asyncio
async def test_child_attaches_group_and_only_writes_own_output(tmp_path, fake_sdk):
    import time
    manager = OfflineManager(tmp_path)
    await manager._prepare_user(context(), None, active=True)
    manager.registry["alice"]["task_deadline"] = time.time() + 600
    child = context(run="child-run")
    child.subtask_id, child.task_group_id = "child-one", "run-1"
    child.output_dir = "/tasks/run-1/child-one/output"
    async with manager.child_task(child):
        scope = _task.get()["backend"].scope
        assert scope["write"] == ["/workspace/tasks/run-1/child-one/output"]
        assert "/workspace/shared" in scope["read"]
    child.output_dir = "/tasks/run-1/sibling/output"
    with pytest.raises(SandboxUnavailable, match="ownership"):
        async with manager.child_task(child):
            pass
    assert manager.registry["alice"]["state"] == "active"


def manifest(root, run, project="project-1"):
    import hashlib
    base = root / "projects" / hashlib.sha256(b"alice").hexdigest() / project / "tasks" / run
    result = {"user_id": "alice", "project_id": project, "skills": []}
    for name in ("inputs", "formal", "candidate"):
        path = base / name
        path.mkdir(parents=True)
        result[f"{name}_dir"] = str(path)
    return result


@pytest.mark.asyncio
async def test_runs_reuse_instance_but_get_distinct_restricted_views(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    first_manifest = manifest(tmp_path, "first")
    second_manifest = manifest(tmp_path, "second", project="project-2")
    _, first = await manager._prepare_user(context(), first_manifest)
    second_context = context(run="second")
    second_context.project_id = "project-2"
    _, second = await manager._prepare_user(second_context, second_manifest)
    assert len(fake_sdk.created) == 1
    assert first["instance_id"] == second["instance_id"]
    first_candidate = first["task_view"]["aliases"]["/workspace/candidate"]
    second_candidate = second["task_view"]["aliases"]["/workspace/candidate"]
    assert first_candidate != second_candidate
    assert first_candidate not in second["task_view"]["scope"]["read"]
    assert first_candidate not in second["task_view"]["scope"]["write"]
    assert second["task_view"]["scope"]["write"] == [second_candidate]


@pytest.mark.asyncio
async def test_fixed_project_instruction_does_not_follow_latest_pointer(tmp_path, fake_sdk):
    import hashlib
    manager = OfflineManager(tmp_path)
    project_manifest = manifest(tmp_path, "first")
    root = tmp_path / "users" / hashlib.sha256(b"alice").hexdigest() / "projects/project-1/instructions"
    versions = []
    for content in (b"First published instructions", b"Newer instructions"):
        version = hashlib.sha256(content).hexdigest()
        entry = f"versions/{version}/AGENTS.md"
        target = root / entry
        target.parent.mkdir(parents=True)
        target.write_bytes(content)
        versions.append({"version": version, "entry": entry, "sha256": version})
    (root / "published.json").write_text(json.dumps(versions[1]))
    project_manifest["instruction_version"] = versions[0]
    _, _, view = manager._paths(context(), project_manifest)
    release = tmp_path / "users" / hashlib.sha256(b"alice").hexdigest() / "managed/releases" / view["release"]
    assert (release / "instructions/project/AGENTS.md").read_bytes() == b"First published instructions"
    project_manifest["instruction_version"] = None
    _, _, view = manager._paths(context(), project_manifest)
    assert not (release.parent / view["release"] / "instructions/project/AGENTS.md").exists()


@pytest.mark.asyncio
async def test_task_cleanup_keeps_clean_instance_for_next_group(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    async with manager.task(context(), None) as proxy:
        await proxy.aexecute("true")
        assert manager.registry["alice"]["state"] == "active"
        assert fake_sdk.created[0]["timeout"].total_seconds() == 660
    first = dict(manager.registry["alice"])
    assert first["state"] == "warm" and first["task_group_id"] is None
    async with manager.task(context(run="run-2"), None):
        assert manager.registry["alice"]["task_group_id"] == "run-2"
    assert len(fake_sdk.created) == 1
    assert manager.registry["alice"]["generation"] == first["generation"]
    sandbox = fake_sdk.instances[first["instance_id"]]
    assert any(call.args[0].total_seconds() == 660 for call in sandbox.renew.await_args_list)


@pytest.mark.asyncio
async def test_unconfirmed_process_cleanup_destroys_instance(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    async with manager.task(context(), None):
        sandbox = next(iter(fake_sdk.instances.values()))
        previous = sandbox.commands.run.side_effect
        async def bad_cleanup(args, opts):
            result = await previous(args, opts)
            if json.loads(base64.b64decode(shlex.split(args)[-1]))["op"] == "cleanup":
                result.text = '{"clean": false}'
            return result
        sandbox.commands.run.side_effect = bad_cleanup
    assert manager.registry["alice"]["state"] == "absent"
    assert manager.registry["alice"]["instance_id"] is None


@pytest.mark.asyncio
async def test_unknown_child_result_cannot_be_cleared_by_parent_cleanup(tmp_path, fake_sdk):
    manager = OfflineManager(tmp_path)
    async with manager.task(context(), None):
        # Another child worker discovers an unknown mutation. Parent local state
        # still looks healthy, but the durable generation is quarantined.
        manager.registry["alice"].update(state="quarantined", unknown_operation_id="child-operation")
    assert manager.registry["alice"]["state"] == "absent"
    assert manager.registry["alice"]["instance_id"] is None
    assert manager.registry["alice"]["unknown_operation_id"] == "child-operation"


@pytest.mark.asyncio
async def test_durable_child_lease_fences_cancelled_and_expired_workers(tmp_path, monkeypatch):
    from datetime import datetime, timezone, timedelta
    from app.agent.sandbox import persistent
    manager = OfflineManager(tmp_path)
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(status="running", lease_until=now + timedelta(seconds=60), deadline=now + timedelta(seconds=600))
    session = SimpleNamespace(scalar=AsyncMock(return_value=row))
    @asynccontextmanager
    async def factory():
        yield session
    monkeypatch.setattr(persistent, "session_factory", factory)
    state = {"subtask_id": "child", "user_id": "alice", "task_group_id": "parent", "subtask_lease_token": "token"}
    check = PersistentSandboxManager._check_child
    await check(manager, state)
    params = session.scalar.call_args.args[0].compile().params
    assert "token" in params.values() and "parent" in params.values()
    row.status = "cancelled"
    with pytest.raises(SandboxUnavailable, match="stale"):
        await check(manager, state)
    row.status, row.lease_until = "running", now - timedelta(seconds=1)
    with pytest.raises(SandboxUnavailable, match="stale"):
        await check(manager, state)
    with pytest.raises(SandboxUnavailable, match="token"):
        await check(manager, {**state, "subtask_lease_token": None})


@pytest.mark.asyncio
async def test_proxy_revalidates_live_grant_before_each_operation(tmp_path, fake_sdk, monkeypatch):
    from fastapi import HTTPException
    from app.workspaces.service import workspace_service
    manager = OfflineManager(tmp_path)
    manager._authorize = PersistentSandboxManager._authorize.__get__(manager)
    guard = AsyncMock(return_value={"scope": {}})
    monkeypatch.setattr(workspace_service, "require_authorization", guard)
    _, entry = await manager._prepare_user(context(), None, active=True)
    backend = SimpleNamespace(aexecute=AsyncMock(return_value="completed"))
    token = _task.set({**entry, "identity": ("alice", "project-1", "run-1"), "deadline": float("inf"), "backend": backend})
    try:
        await manager.proxy(context()).aexecute("true")
        guard.side_effect = HTTPException(403, "Approved workspace task required")
        with pytest.raises(HTTPException):
            await manager.proxy(context()).aexecute("must not run")
    finally:
        _task.reset(token)
    assert backend.aexecute.await_count == 1
    assert guard.await_count == 3  # Before and after the known command, then revoked.


@pytest.mark.asyncio
async def test_shared_write_requires_current_explicit_scope_grant(tmp_path, monkeypatch):
    from app.workspaces.service import workspace_service
    manager = OfflineManager(tmp_path)
    grant = AsyncMock(return_value={"scope": {}})
    monkeypatch.setattr(workspace_service, "require_authorization", grant)
    ctx = context()
    ctx.shared_write_authorized = True
    with pytest.raises(SandboxUnavailable, match="Shared"):
        await PersistentSandboxManager._authorize(manager, ctx)
    grant.return_value = {"scope": {"shared_write_authorized": True}}
    ctx.task_group_id = "parent-run"
    await PersistentSandboxManager._authorize(manager, ctx)
    grant.assert_awaited_with("alice", "project-1", "parent-run")


@pytest.mark.asyncio
async def test_backend_passes_scope_and_clamps_command_timeout(fake_sdk):
    sandbox = fake_sdk("test")
    scope = {"read": ["/workspace/shared"], "write": ["/workspace/candidate"], "cwd": "/workspace/candidate"}
    backend = OpenSandboxBackend(sandbox, 100, scope=scope)
    await backend.aexecute("true", timeout=120)
    args, kwargs = sandbox.commands.run.call_args
    assert isinstance(args[0], str)  # execd 1.1.0 requires the command wire field.
    assert json.loads(base64.b64decode(shlex.split(args[0])[-1]))["scope"] == scope
    assert kwargs["opts"].timeout.total_seconds() == 60
