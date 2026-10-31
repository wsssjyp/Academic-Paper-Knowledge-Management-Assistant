"""Offline adapter/governance contracts; no remote sandbox or kernel isolation."""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from copy import deepcopy
import json
from types import SimpleNamespace
import time

import pytest
from langgraph.store.memory import InMemoryStore

from app.agent.sandbox.backend import OpenSandboxBackend
from app.agent.sandbox.manager import SandboxManager, SandboxUnavailable, _task, _NAMESPACE


def context(**changes):
    return SimpleNamespace(**({"user_id": "user-a", "project_id": "project-a",
                              "run_id": "run-a", "read_only_scope": False,
                              "task_authorized": True} | changes))


def manager(tmp_path, *, backend="postgres", store=None, **changes):
    config = SimpleNamespace(**({"sandbox_enabled": True,
                                 "sandbox_isolation_profile": "paper-offline-v1",
                                 "sandbox_storage_root": str(tmp_path),
                                 "sandbox_run_timeout_seconds": 600} | changes))
    return SandboxManager(SimpleNamespace(backend=backend,
                                          store=store if store is not None else InMemoryStore()), config)


def manifest(tmp_path):
    value = {"user_id": "user-a", "project_id": "project-a", "skills": []}
    for name in ("inputs", "formal", "candidate"):
        directory = tmp_path / name
        directory.mkdir()
        value[f"{name}_dir"] = str(directory)
    return value


@pytest.mark.parametrize("config,resource,ctx,message", [
    ({"sandbox_enabled": False}, {}, {}, "disabled"),
    ({"sandbox_isolation_profile": "unsupported"}, {}, {}, "isolation profile"),
    ({}, {"backend": "memory"}, {}, "persistent Postgres"),
    ({}, {"store": None}, {}, "persistent Postgres"),
    ({}, {}, {"read_only_scope": True}, "root task authorization"),
    ({}, {}, {"task_authorized": False}, "root task authorization"),
    ({}, {}, {"project_id": None}, "project binding"),
])
def test_gate_rejects_unauthorized_execution(tmp_path, config, resource, ctx, message):
    control = manager(tmp_path, **config)
    for name, value in resource.items():
        setattr(control.resources, name, value)
    with pytest.raises(SandboxUnavailable, match=message):
        control._gate(context(**ctx))


def test_gate_prewarm_still_requires_root_and_project(tmp_path):
    control = manager(tmp_path)
    control._gate(context(task_authorized=False), authorization=False)
    with pytest.raises(SandboxUnavailable, match="root task authorization"):
        control._gate(context(read_only_scope=True), authorization=False)


def test_manifest_valid_mounts_have_stable_digest(tmp_path):
    control = manager(tmp_path)
    value = manifest(tmp_path)
    skill = tmp_path / "skill"
    skill.mkdir()
    value["skills"] = [{"namespace": "user", "name": "latex", "directory": str(skill)}]
    paths, digest = control._manifest(context(), value)
    assert set(paths) == {"inputs", "formal", "candidate", "skills/user/latex"}
    assert len(digest) == 64
    assert control._manifest(context(), dict(reversed(list(value.items()))))[1] == digest


@pytest.mark.parametrize("owner", [{"user_id": "other"}, {"project_id": "other"}])
def test_manifest_rejects_foreign_owner(tmp_path, owner):
    with pytest.raises(SandboxUnavailable, match="ownership inconsistent"):
        manager(tmp_path)._manifest(context(), manifest(tmp_path) | owner)


def test_manifest_rejects_mount_escape(tmp_path):
    root = tmp_path / "storage"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    value = manifest(root)
    value["candidate_dir"] = str(root / ".." / "outside")
    with pytest.raises(SandboxUnavailable, match="outside persistent storage"):
        manager(root)._manifest(context(), value)


@pytest.mark.parametrize("same_directory", [False, True])
def test_manifest_rejects_overlapping_read_write_mounts(tmp_path, same_directory):
    value = manifest(tmp_path)
    nested = tmp_path / "formal" / "nested"
    nested.mkdir()
    value["candidate_dir"] = str(tmp_path / "formal" if same_directory else nested)
    with pytest.raises(SandboxUnavailable, match="overlap"):
        manager(tmp_path)._manifest(context(), value)


@pytest.mark.parametrize("namespace,name", [("other", "latex"), ("user", "../escape")])
def test_manifest_rejects_invalid_skill_identity(tmp_path, namespace, name):
    value = manifest(tmp_path)
    value["skills"] = [{"namespace": namespace, "name": name, "directory": value["inputs_dir"]}]
    with pytest.raises(SandboxUnavailable, match="Invalid skill mount"):
        manager(tmp_path)._manifest(context(), value)


def test_manifest_rejects_duplicate_skill_identity(tmp_path):
    value = manifest(tmp_path)
    skill = tmp_path / "skill"
    skill.mkdir()
    entry = {"namespace": "builtin", "name": "latex", "directory": str(skill)}
    value["skills"] = [entry, entry.copy()]
    with pytest.raises(SandboxUnavailable, match="Duplicate skill mount"):
        manager(tmp_path)._manifest(context(), value)


class ScriptedRemote:
    """Decode the actual adapter wire payload, without using SDK networking."""
    id = "instance-a"

    def __init__(self, *, exit_code=0, delay=0):
        self.commands = self
        self.calls = []
        self.files = {}
        self.exit_code = exit_code
        self.delay = delay
        self.metadata = {"user_id": "user-a", "project_id": "project-a"}

    async def get_info(self):
        return SimpleNamespace(metadata=self.metadata)

    async def run(self, command, *, opts):
        import shlex
        argv = shlex.split(command)
        assert argv[:2] == ["/usr/bin/python3", "/opt/paper/offline_runner.py"]
        payload = json.loads(base64.b64decode(argv[2]))
        self.calls.append((payload, opts))
        if self.delay:
            await asyncio.sleep(self.delay)
        op = payload["op"]
        output = "ok"
        if op == "upload":
            path = payload["path"]
            self.files[path] = (b"" if payload["first"] else self.files[path]) + base64.b64decode(payload["content"])
        elif op == "stat":
            output = str(len(self.files[payload["path"]]))
        elif op == "download":
            offset = payload["offset"]
            output = base64.b64encode(self.files[payload["path"]][offset:offset + 32768]).decode()
        return SimpleNamespace(exit_code=self.exit_code, text=output,
                               logs=SimpleNamespace(stderr=[]), error=None)


@pytest.mark.parametrize("size", [0, 32768, 32769, 100000])
def test_binary_upload_download_roundtrip_and_unprivileged_options(size):
    async def run():
        remote = ScriptedRemote()
        backend = OpenSandboxBackend(remote, command_timeout=90)
        content = (bytes(range(256)) * ((size + 255) // 256))[:size]
        path = "/workspace/candidate/bytes.bin"
        uploaded = await backend.aupload_files([(path, content)])
        downloaded = await backend.adownload_files([path])
        assert uploaded[0].error is None
        assert downloaded[0].error is None
        assert downloaded[0].content == content
        uploads = [payload for payload, _ in remote.calls if payload["op"] == "upload"]
        assert len(uploads) == max(1, (size + 32767) // 32768)
        assert len({payload["transfer"] for payload in uploads}) == 1
        assert [payload["first"] for payload in uploads] == [True] + [False] * (len(uploads) - 1)
        assert [payload["last"] for payload in uploads] == [False] * (len(uploads) - 1) + [True]
        for _, opts in remote.calls:
            assert (opts.uid, opts.gid) == (1000, 1000)
            assert opts.working_directory == "/workspace/candidate"
            assert opts.timeout.total_seconds() == 60
            assert opts.envs == {"HOME": "/workspace/candidate", "TMPDIR": "/workspace/candidate",
                                 "PYTHONDONTWRITEBYTECODE": "1"}
    asyncio.run(run())


@pytest.mark.parametrize("method,args", [("aexecute", ("echo test",)),
                                         ("aupload_files", ([("/workspace/candidate/a", b"x")],)),
                                         ("adownload_files", (["/workspace/candidate/a"],))])
def test_unknown_remote_exit_is_propagated(method, args):
    async def run():
        remote = ScriptedRemote(exit_code=None)
        remote.files["/workspace/candidate/a"] = b"x"
        with pytest.raises(RuntimeError, match="outcome unknown"):
            await getattr(OpenSandboxBackend(remote), method)(*args)
        assert len(remote.calls) == 1
    asyncio.run(run())


class RecordingStore(InMemoryStore):
    def __init__(self):
        super().__init__()
        self.writes = []

    async def aput(self, namespace, key, value, **kwargs):
        self.writes.append((namespace, key, deepcopy(value)))
        return await super().aput(namespace, key, value, **kwargs)


@asynccontextmanager
async def authorized_proxy(tmp_path, *, remote=None, deadline=None):
    store = RecordingStore()
    control = manager(tmp_path, store=store)
    remote = remote or ScriptedRemote()
    backend = OpenSandboxBackend(remote)
    await store.aput(_NAMESPACE, "instances", {remote.id: {"user_id": "user-a", "project_id": "project-a"}})
    state = {"identity": ("user-a", "project-a", "run-a"), "instance_id": remote.id,
             "backend": backend, "deadline": deadline if deadline is not None else time.monotonic() + 10}
    token = _task.set(state)
    try:
        yield control.proxy(context()), store, state, remote
    finally:
        _task.reset(token)


def test_proxy_success_logs_started_and_completed(tmp_path):
    async def run():
        async with authorized_proxy(tmp_path) as (proxy, store, state, remote):
            result = await proxy.aexecute("echo test")
            assert result.exit_code == 0
            writes = [entry for entry in store.writes if entry[0] == ("sandbox", "operations", "user-a", "run-a")]
            assert [entry[2]["status"] for entry in writes] == ["started", "completed"]
            assert writes[0][1] == writes[1][1]
            assert all(entry[2]["kind"] == "aexecute" for entry in writes)
            assert not state.get("quarantined")
            assert len(remote.calls) == 1
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["unknown", "timeout"])
def test_proxy_ambiguous_operation_quarantines_and_prevents_replay(tmp_path, failure):
    async def run():
        remote = ScriptedRemote(exit_code=None if failure == "unknown" else 0,
                                delay=0.1 if failure == "timeout" else 0)
        deadline = time.monotonic() + (0.025 if failure == "timeout" else 10)
        async with authorized_proxy(tmp_path, remote=remote, deadline=deadline) as (proxy, store, state, _):
            error = RuntimeError if failure == "unknown" else TimeoutError
            with pytest.raises(error):
                await proxy.aexecute("mutate")
            assert state["quarantined"] is True
            writes = [entry for entry in store.writes if entry[0][:2] == ("sandbox", "operations")]
            assert [entry[2]["status"] for entry in writes] == ["started", "unknown"]
            with pytest.raises(SandboxUnavailable, match="will not be replayed"):
                await proxy.aexecute("mutate")
            assert len(remote.calls) == 1
            assert len([entry for entry in store.writes if entry[0][:2] == ("sandbox", "operations")]) == 2
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["identity", "deadline", "store", "remote"])
def test_proxy_rechecks_task_and_instance_ownership_before_execution(tmp_path, failure):
    async def run():
        async with authorized_proxy(tmp_path) as (proxy, store, state, remote):
            if failure == "identity":
                state["identity"] = ("other", "project-a", "run-a")
            elif failure == "deadline":
                state["deadline"] = time.monotonic() - 1
            elif failure == "store":
                await store.aput(_NAMESPACE, "instances", {remote.id: {"user_id": "other", "project_id": "project-a"}})
            else:
                remote.metadata["project_id"] = "other"
            with pytest.raises(SandboxUnavailable):
                await proxy.aexecute("mutate")
            assert remote.calls == []
            assert not any(entry[0][:2] == ("sandbox", "operations") for entry in store.writes)
    asyncio.run(run())


def test_proxy_rejects_calls_without_active_task(tmp_path):
    async def run():
        with pytest.raises(SandboxUnavailable, match="active authorized task"):
            await manager(tmp_path).proxy(context()).aexecute("mutate")
    asyncio.run(run())


def test_exhausted_cumulative_run_budget_prevents_remote_preparation(tmp_path, monkeypatch):
    from app.workspaces import service

    @asynccontextmanager
    async def lock(_user_id):
        yield

    monkeypatch.setattr(service, "user_execution_lock", lock)

    async def run():
        control = manager(tmp_path)
        await control.resources.store.aput(("sandbox", "budgets", "user-a"), "run-a",
                                          {"used_seconds": 600, "state": "paused"})
        prepared = []

        async def prepare(*args, **kwargs):
            prepared.append(True)
            raise AssertionError("Exhausted budget must not create a sandbox")

        monkeypatch.setattr(control, "_prepare", prepare)
        with pytest.raises(SandboxUnavailable, match="cumulative execution budget exhausted"):
            async with control.task(context(), {}):
                pytest.fail("Budget-exhausted task entered")
        assert prepared == []
    asyncio.run(run())
