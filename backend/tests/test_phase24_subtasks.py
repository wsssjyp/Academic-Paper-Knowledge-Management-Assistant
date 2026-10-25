"""Offline scheduler tests; PostgreSQL locking is separately accepted live."""
import asyncio
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.agent.subagents.durable import DurableSubtaskScheduler, now
from app.agent.subagents.executor import SubagentArgs, SubagentExecutor
from app.agent.state.definitions import require_subtask_transition, SUBTASK_TERMINAL
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from pydantic import BaseModel


class EmptyArgs(BaseModel):
    pass


class MemoryRepository:
    """Explicit test injection; never selected by production initialization."""
    def __init__(self):
        self.rows = {}
        self.lock = asyncio.Lock()

    async def create(self, record):
        async with self.lock:
            if record["id"] not in self.rows:
                self.rows[record["id"]] = {**deepcopy(record), "deadline": now() + timedelta(seconds=600)}
            return deepcopy(self.rows[record["id"]])

    async def list(self, parent):
        return [deepcopy(row) for row in self.rows.values() if row["parent_run_id"] == parent]

    async def candidates(self):
        return [row["id"] for row in self.rows.values() if row["status"] == "queued"]

    async def claim(self, task_id):
        async with self.lock:
            row = self.rows[task_id]
            if sum(item["status"] == "running" and item["parent_run_id"] == row["parent_run_id"]
                   for item in self.rows.values()) >= 2:
                return None
            row.update(status="running", lease_token=str(uuid4()), attempts=1)
            return deepcopy(row)

    async def heartbeat(self, task_id, token):
        row = self.rows[task_id]
        return row["status"] == "running" and row["lease_token"] == token

    async def finish(self, task_id, token, status, result):
        if not await self.heartbeat(task_id, token):
            return False
        self.rows[task_id].update(status=status, result=result)
        return True

    async def cancel(self, parent, task_id=None):
        for row in self.rows.values():
            if row["parent_run_id"] == parent and (not task_id or row["id"] == task_id) and row["status"] not in SUBTASK_TERMINAL:
                row.update(status="cancelled", lease_token=None)


def record(identifier, parent="parent"):
    return dict(id=identifier, parent_run_id=parent, status="queued", checkpoint_ns=f"subagent:{identifier}",
                output_dir=f"/tasks/{parent}/{identifier}/output", result={}, payload={}, attempts=0)


def test_rules_reject_terminal_reentry():
    for status in SUBTASK_TERMINAL:
        with pytest.raises(ValueError):
            require_subtask_transition(status, "running")


@pytest.mark.asyncio
async def test_immediate_idempotent_dispatch_and_two_parallel_children():
    repository = MemoryRepository()
    gate = asyncio.Event()
    started = []
    async def execute(row):
        started.append(row["id"])
        await gate.wait()
        return {"final_answer": {"summary": row["id"]}}
    scheduler = DurableSubtaskScheduler(execute, repository)
    try:
        for identifier in ("a", "a", "b", "c"):
            assert (await scheduler.dispatch(record(identifier)))["status"] == "queued"
        assert len(repository.rows) == 3
        await scheduler.tick()
        await asyncio.sleep(0.01)
        assert started == ["a", "b"]
        assert repository.rows["c"]["status"] == "queued"
        gate.set()
        await asyncio.gather(*list(scheduler.tasks.values()))
        await scheduler.tick()
        await asyncio.gather(*list(scheduler.tasks.values()))
        assert all(row["status"] == "completed" for row in await scheduler.wait("parent", timeout=0))
        assert len({row["output_dir"] for row in repository.rows.values()}) == 3
    finally:
        await scheduler.close()


@pytest.mark.asyncio
async def test_cancel_propagates_and_fences_late_completion():
    repository = MemoryRepository()
    async def execute(row):
        await asyncio.Event().wait()
    scheduler = DurableSubtaskScheduler(execute, repository)
    await scheduler.dispatch(record("a"))
    await scheduler.dispatch(record("b"))
    await scheduler.tick()
    await asyncio.sleep(0)
    token = repository.rows["a"]["lease_token"]
    await scheduler.cancel("parent")
    await scheduler.close()
    assert not await repository.finish("a", token, "completed", {"bad": True})
    assert all(row["status"] == "cancelled" for row in await scheduler.list("parent"))


@pytest.mark.asyncio
async def test_failed_child_is_returned_for_parent_review():
    async def execute(row):
        raise RuntimeError("model unavailable")
    scheduler = DurableSubtaskScheduler(execute, MemoryRepository())
    await scheduler.dispatch(record("a"))
    await scheduler.tick()
    await asyncio.gather(*list(scheduler.tasks.values()))
    result = await scheduler.wait("parent", timeout=0)
    assert result[0]["status"] == "failed"
    assert result[0]["result"] == {"error": "model unavailable"}


@pytest.mark.asyncio
async def test_executor_preserves_parent_scope_and_rejects_recursive_delegation():
    registry = ToolRegistry()
    async def handler(args, context):
        return {}
    registry.register(ToolSpec(name="read", description="read", args_schema=BaseModel,
                               handler=handler, remote=True))
    registry.register(ToolSpec(name="write", description="write", args_schema=BaseModel,
                               handler=handler, remote=True, read_only=False))
    scheduler = DurableSubtaskScheduler(handler, MemoryRepository())
    executor = SubagentExecutor(SimpleNamespace(tools=registry), scheduler)
    context = ToolContext(run_id="parent", root_run_id="parent", user_id="user", project_id="project",
                          thread_id="thread", tool_call_id="call", allowed_tools=["read", "write"])
    first = await executor.run(SubagentArgs(goal="research"), context)
    second = await executor.run(SubagentArgs(goal="research"), context)
    assert first["subagent"]["id"] == second["subagent"]["id"]
    saved = next(iter(scheduler.repository.rows.values()))
    assert saved["payload"]["allowed_tools"] == ["read"]
    assert saved["project_id"] == "project"
    assert saved["checkpoint_ns"].startswith("subagent:")
    with pytest.raises(ValueError, match="cannot delegate"):
        await executor.run(SubagentArgs(goal="nested"), context.model_copy(update={"read_only_scope": True}))


@pytest.mark.asyncio
async def test_real_graph_waits_then_returns_child_result_to_parent_model():
    from app.agent.runtime.core import AgentRuntime
    from app.agent.subagents.executor import register_subagent_tool
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    class Model:
        def __init__(self):
            self.inputs = []
            self.responses = [AIMessage(content="", tool_calls=[{"name": "delegate_subagent", "id": "dispatch",
                "args": {"goal": "bounded research"}, "type": "tool_call"}]),
                AIMessage(content='{"summary":"premature"}'), AIMessage(content='{"summary":"reviewed result"}')]
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            self.inputs.append(messages)
            return self.responses.pop(0)
    async def child(row):
        return {"final_answer": {"summary": "child finding"}, "evidence": [{"id": "child-evidence"}]}
    registry, model = ToolRegistry(), Model()
    runtime = AgentRuntime(model=model, tools=registry, checkpointer=InMemorySaver())
    scheduler = DurableSubtaskScheduler(child, MemoryRepository())
    runtime.subtask_scheduler = scheduler
    register_subagent_tool(registry, SubagentExecutor(runtime, scheduler))
    async def worker():
        while True:
            await scheduler.tick()
            await asyncio.sleep(.01)
    worker_task = asyncio.create_task(worker())
    try:
        result = await runtime.invoke(run_id="parent", user_id="u", thread_id="t", goal="research")
        assert result["final_answer"]["summary"] == "reviewed result"
        assert "child finding" in str(model.inputs[-1])
        assert result["subagents"][0]["status"] == "completed"
        assert any(item["id"] == "child-evidence" for item in result["evidence"])
    finally:
        worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)
        await scheduler.close()


@pytest.mark.asyncio
async def test_sql_recovery_never_requeues_possible_mutations(monkeypatch):
    from contextlib import asynccontextmanager
    from app.agent.subagents import durable
    row = SimpleNamespace(id="child", parent_run_id="p", status="running", deadline=now() + timedelta(seconds=60),
        lease_until=now() - timedelta(seconds=1), lease_token="old", payload={"may_mutate": True}, result={})
    parent = SimpleNamespace(status="running")
    class Session:
        def __init__(self):
            self.responses = iter((parent, row))
        async def get(self, model, key):
            return row
        async def scalar(self, query):
            return next(self.responses)
    @asynccontextmanager
    async def scope():
        yield Session()
    monkeypatch.setattr(durable, "session_scope", scope)
    assert await durable.SQLSubtaskRepository().claim("child") is None
    assert row.status == "unknown"
    assert row.lease_token is None
    assert "no replay" in row.result["error"]


@pytest.mark.asyncio
async def test_checkpoint_fencing_rejects_expired_worker():
    from app.agent.subagents.checkpoints import FencedNamespaceSaver
    from langgraph.checkpoint.memory import InMemorySaver
    async def expired():
        return False
    saver = FencedNamespaceSaver(InMemorySaver(), "subagent:child", expired)
    with pytest.raises(RuntimeError, match="lease"):
        await saver.aput_writes({"configurable": {"thread_id": "thread", "checkpoint_id": "old"}},
                               [("messages", "stale")], "worker")


@pytest.mark.asyncio
async def test_parent_graph_failure_cancels_children_before_cleanup():
    from app.agent.runtime.core import AgentRuntime
    from langgraph.checkpoint.memory import InMemorySaver
    class Model:
        async def ainvoke(self, messages):
            raise RuntimeError("parent model failed")
    async def child(row):
        await asyncio.Event().wait()
    scheduler = DurableSubtaskScheduler(child, MemoryRepository())
    await scheduler.dispatch(record("child"))
    await scheduler.tick()
    await asyncio.sleep(0)
    runtime = AgentRuntime(model=Model(), tools=ToolRegistry(), checkpointer=InMemorySaver())
    runtime.subtask_scheduler = scheduler
    with pytest.raises(RuntimeError, match="parent model failed"):
        await runtime.invoke(run_id="parent", user_id="u", thread_id="t", goal="research")
    assert (await scheduler.list("parent"))[0]["status"] == "cancelled"
    assert not scheduler.tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_workspace_holder_survives_distinct_langgraph_node_contexts(monkeypatch, persistent):
    from contextlib import AsyncExitStack, asynccontextmanager
    from app.agent.runtime import core
    from app.agent.sandbox.manager import _task
    from app.workspaces.service import _held
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    monkeypatch.setattr(core.settings, "sandbox_user_enabled", persistent)
    from unittest.mock import AsyncMock
    from app.workspaces import service
    session = SimpleNamespace(execute=AsyncMock())
    @asynccontextmanager
    async def lease():
        yield session
    monkeypatch.setattr(service, "lease_session_factory", lease)
    owners, tool_contexts = [], []
    @asynccontextmanager
    async def sandbox():
        token = _task.set({"identity": ("u", "p", "parent")})
        owners.append(asyncio.current_task())
        try:
            yield
        finally:
            owners.append(asyncio.current_task())
            _task.reset(token)
    async def enter(state):
        runtime._workspace_stack = AsyncExitStack()
        await runtime._workspace_stack.enter_async_context(service.user_execution_lock("u"))
        await runtime._workspace_stack.enter_async_context(sandbox())
    class Model:
        def __init__(self):
            self.iteration = 0
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            self.iteration += 1
            if self.iteration < 3:
                return AIMessage(content="", tool_calls=[{"name": "file_read", "id": str(self.iteration), "args": {}, "type": "tool_call"}])
            return AIMessage(content='{"summary":"done"}')
    async def read(args, context):
        tool_contexts.append(_task.get())
        assert "u" in _held.get()
        return {"content": "read"}
    registry = ToolRegistry()
    registry.register(ToolSpec(name="file_read", description="read", args_schema=EmptyArgs,
        handler=read, read_only=True, tags=("workspace",)))
    runtime = core.AgentRuntime(model=Model(), tools=registry, checkpointer=InMemorySaver())
    monkeypatch.setattr(runtime, "_enter_workspace", enter)
    result = await runtime.invoke(run_id="parent", thread_id="t", user_id="u", project_id="p",
        goal="read", task_type="writing", subtask_scope={"task_authorized": True})
    assert result["final_answer"]["summary"] == "done"
    assert len(tool_contexts) == 2 and all(item["identity"] == ("u", "p", "parent") for item in tool_contexts)
    assert len(owners) == 2 and owners[0] is owners[1]


    assert "u" not in _held.get()
    assert session.execute.await_count == 2  # acquire and release, no leaked lock

@pytest.mark.asyncio
@pytest.mark.parametrize('persistent', [False, True])
@pytest.mark.parametrize('exit_reason', ['failure', 'cancel'])
async def test_workspace_lock_cleanup_after_partial_preparation(monkeypatch, persistent, exit_reason):
    from contextlib import AsyncExitStack, asynccontextmanager
    from unittest.mock import AsyncMock
    from app.agent.runtime import core
    from app.workspaces import service
    monkeypatch.setattr(core.settings, 'sandbox_user_enabled', persistent)
    session = SimpleNamespace(execute=AsyncMock())
    @asynccontextmanager
    async def lease():
        yield session
    monkeypatch.setattr(service, 'lease_session_factory', lease)
    preparing = asyncio.Event()
    runtime = core.AgentRuntime(model=object(), tools=ToolRegistry())
    async def enter(state):
        runtime._workspace_stack = AsyncExitStack()
        await runtime._workspace_stack.enter_async_context(service.user_execution_lock('u'))
        preparing.set()
        if exit_reason == 'failure':
            raise RuntimeError('preparation failed before sandbox entry')
        await asyncio.Event().wait()
    async def graph(value, config):
        await runtime._prepare_workspace(value)
        pytest.fail('No workspace tool may execute')
    monkeypatch.setattr(runtime, '_enter_workspace', enter)
    runtime.graph = SimpleNamespace(ainvoke=graph)
    state = {'control': {'run_id': 'r'}, 'thread_data': {'user_id': 'u'}}
    invocation = asyncio.create_task(runtime._invoke_graph(state, {}))
    await asyncio.wait_for(preparing.wait(), 3)
    if exit_reason == 'cancel':
        invocation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(invocation, 3)
    else:
        with pytest.raises(RuntimeError, match='preparation failed before sandbox entry'):
            await asyncio.wait_for(invocation, 3)
    assert session.execute.await_count == 2
    assert 'u' not in service._held.get()
    assert runtime._workspace_stack is None and runtime._workspace_holder is None


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_holder_revocation_interrupts_model_without_waiting_for_another_tool(monkeypatch, persistent):
    from contextlib import AsyncExitStack, asynccontextmanager
    from app.agent.runtime import core
    from app.agent.sandbox.manager import _task
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    monkeypatch.setattr(core.settings, "sandbox_user_enabled", persistent)
    model_waiting, cleaned = asyncio.Event(), asyncio.Event()
    @asynccontextmanager
    async def sandbox():
        token = _task.set({"identity": ("u", "p", "parent")})
        try:
            yield
        finally:
            _task.reset(token)
            cleaned.set()
    async def enter(state):
        runtime._workspace_stack = AsyncExitStack()
        await runtime._workspace_stack.enter_async_context(sandbox())
    class Model:
        calls = 0
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(content="", tool_calls=[{"name": "file_read", "id": "first", "args": {}, "type": "tool_call"}])
            model_waiting.set()
            await asyncio.Event().wait()
    async def read(args, context):
        return {"content": "read"}
    registry = ToolRegistry()
    registry.register(ToolSpec(name="file_read", description="read", args_schema=EmptyArgs,
        handler=read, read_only=True, tags=("workspace",)))
    runtime = core.AgentRuntime(model=Model(), tools=registry, checkpointer=InMemorySaver())
    monkeypatch.setattr(runtime, "_enter_workspace", enter)
    invocation = asyncio.create_task(runtime.invoke(run_id="parent", thread_id="t", user_id="u", project_id="p",
        goal="read", task_type="writing", subtask_scope={"task_authorized": True}))
    await asyncio.wait_for(model_waiting.wait(), 3)
    runtime._workspace_holder.cancel()  # manager heartbeat revokes its owner
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(invocation, 3)
    assert cleaned.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_cancelling_queued_preparation_does_not_wait_for_capacity(monkeypatch, persistent):
    from app.agent.runtime import core
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    monkeypatch.setattr(core.settings, "sandbox_user_enabled", persistent)
    preparing, cleaned = asyncio.Event(), asyncio.Event()
    class Model:
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            return AIMessage(content="", tool_calls=[{"name": "file_read", "id": "first", "args": {}, "type": "tool_call"}])
    async def enter(state):
        preparing.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
    async def read(args, context):
        raise AssertionError("No capacity was acquired")
    registry = ToolRegistry()
    registry.register(ToolSpec(name="file_read", description="read", args_schema=EmptyArgs,
        handler=read, read_only=True, tags=("workspace",)))
    runtime = core.AgentRuntime(model=Model(), tools=registry, checkpointer=InMemorySaver())
    monkeypatch.setattr(runtime, "_enter_workspace", enter)
    invocation = asyncio.create_task(runtime.invoke(run_id="parent", thread_id="t", user_id="u", project_id="p",
        goal="read", task_type="writing", subtask_scope={"task_authorized": True}))
    await asyncio.wait_for(preparing.wait(), 3)
    invocation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(invocation, 3)
    assert cleaned.is_set()
