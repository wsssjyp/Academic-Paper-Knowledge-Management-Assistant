from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel
from langgraph.store.memory import InMemoryStore
from types import SimpleNamespace
from contextlib import asynccontextmanager

from app.agent.runtime.core import AgentRuntime
from app.agent.subagents.executor import SubagentExecutor, SubagentArgs, register_subagent_tool
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.mcp_tools.contracts import MCPUnavailable


class EmptyArgs(BaseModel):
    pass


class Model:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.inputs = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.inputs.append(list(messages))
        return self.responses.pop(0)


def final(text):
    return AIMessage(content='{"summary":"' + text + '","claims":[],"citations":[]}')


@pytest.mark.asyncio
async def test_stable_conversation_incremental_input_and_context_replacement():
    model = Model(final("one"), final("two"))
    runtime = AgentRuntime(model=model, tools=ToolRegistry(), checkpointer=InMemorySaver())
    await runtime.invoke(run_id="a", thread_id="conversation", user_id="u", goal="first", memory={"work_notes": {"content": "old"}})
    await runtime.invoke(run_id="b", thread_id="conversation", user_id="u", goal="second", memory={"work_notes": {"content": "new"}})
    state = await runtime.graph.aget_state(runtime._config("conversation"))
    assert [m.content for m in state.values["messages"] if isinstance(m, HumanMessage)] == ["first", "second"]
    systems = [m for m in state.values["messages"] if isinstance(m, SystemMessage)]
    assert len(systems) == 1 and '"new"' in systems[0].content and '"old"' not in systems[0].content
    assert state.values["model_iterations"] == 1
    assert state.values["control"]["run_id"] == "b"
    assert {m.id for m in state.values["messages"] if isinstance(m, AIMessage)} == {"a:answer", "b:answer"}
    # Duplicate queue delivery observes the saved final state, without model calls.
    await runtime.invoke(run_id="b", thread_id="conversation", user_id="u", goal="second")
    assert len(model.inputs) == 2


@pytest.mark.asyncio
async def test_checkpoint_after_each_tool_does_not_replay_completed_tool():
    counts = {"first": 0, "second": 0}
    registry, saver = ToolRegistry(), InMemorySaver()
    async def first(args, context):
        counts["first"] += 1
        return {"value": "saved"}
    async def second(args, context):
        counts["second"] += 1
        if counts["second"] == 1:
            raise MCPUnavailable("temporary", "temporary interruption")
        return {"value": "recovered"}
    for name, handler in (("first", first), ("second", second)):
        registry.register(ToolSpec(name=name, description=name, args_schema=EmptyArgs, handler=handler, remote=True))
    call = AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": name, "type": "tool_call"} for name in counts])
    runtime = AgentRuntime(model=Model(call), tools=registry, checkpointer=saver)
    with pytest.raises(MCPUnavailable):
        await runtime.invoke(run_id="r", thread_id="t", user_id="u", goal="lookup")
    saved = await runtime.graph.aget_state(runtime._config("t"))
    assert saved.values["tool_cursor"] == 1
    assert saved.next == ("tools",)
    recovered = AgentRuntime(model=Model(final("recovered")), tools=registry, checkpointer=saver)
    result = await recovered.invoke(run_id="r", thread_id="t", user_id="u", goal="lookup")
    assert counts == {"first": 1, "second": 2}
    assert len(result["receipts"]) == 2
    assert len([m for m in result["messages"] if isinstance(m, HumanMessage)]) == 1
    assert len([m for m in result["messages"] if isinstance(m, ToolMessage)]) == 2


@pytest.mark.asyncio
async def test_cancel_interrupt_closes_tool_pairs_and_allows_next_turn():
    registry = ToolRegistry()
    async def forbidden(args, context):
        raise AssertionError("rejected tool must not run")
    registry.register(ToolSpec(name="write", description="write", args_schema=EmptyArgs, handler=forbidden, requires_approval=True))
    call = AIMessage(content="", tool_calls=[{"name": "write", "args": {}, "id": "write-1", "type": "tool_call"}])
    runtime = AgentRuntime(model=Model(call, final("next")), tools=registry, checkpointer=InMemorySaver())
    paused = await runtime.invoke(run_id="old", thread_id="t", user_id="u", goal="write")
    assert paused["__interrupt__"]
    await runtime.request_cancel("old", thread_id="t")
    state = await runtime.graph.aget_state(runtime._config("t"))
    assert state.next == ()
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "write-1" for m in state.values["messages"])
    result = await runtime.invoke(run_id="new", thread_id="t", user_id="u", goal="next")
    assert result["final_answer"]["summary"] == "next"


@pytest.mark.asyncio
async def test_child_uses_shared_persistent_namespace_and_resumes_by_stable_identity():
    saver, registry = InMemorySaver(), ToolRegistry()
    runtime = AgentRuntime(model=Model(final("child")), tools=registry, checkpointer=saver)
    executor = SubagentExecutor(runtime)
    context = ToolContext(run_id="parent", thread_id="thread", user_id="u", tool_call_id="delegate-1")
    first = await executor.run(SubagentArgs(goal="read"), context)
    second = await executor.run(SubagentArgs(goal="read"), context)
    assert first == second
    ref = first["subagent"]
    saved = await saver.aget_tuple({"configurable": {"thread_id": "thread", "checkpoint_ns": ref["checkpoint_ns"]}})
    assert saved is not None and saved.checkpoint["channel_values"]["control"]["read_only_scope"]


@pytest.mark.asyncio
async def test_delegation_inside_parent_keeps_child_namespace_and_history():
    saver, registry = InMemorySaver(), ToolRegistry()
    delegate = AIMessage(content="", tool_calls=[{"name": "delegate_subagent", "id": "child-call",
        "args": {"goal": "read"}, "type": "tool_call"}])
    runtime = AgentRuntime(model=Model(delegate, final("child"), final("parent")), tools=registry, checkpointer=saver)
    register_subagent_tool(registry, SubagentExecutor(runtime))
    result = await runtime.invoke(run_id="p", thread_id="t", user_id="u", goal="research")
    assert result["final_answer"]["summary"] == "parent"
    assert len(result["subagents"]) == 1
    from app.agent.memory.history import HistoryReader
    from app.agent.state import GRAPH_VERSION
    projection = await HistoryReader(saver).state("t", graph_version=GRAPH_VERSION)
    assert len(projection["subagents"]) == 1
    assert projection["subagents"][0]["messages"][-1]["content"] == final("child").content


@pytest.mark.asyncio
async def test_persistent_resources_never_silently_fall_back(monkeypatch):
    from app.agent.resources import AgentResources
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    def fail(*args, **kwargs):
        raise RuntimeError("database offline")
    monkeypatch.setattr(AsyncPostgresSaver, "from_conn_string", fail)
    resources = AgentResources()
    with pytest.raises(RuntimeError, match="Persistent conversation"):
        await resources.initialize()
    assert resources.checkpointer is None and resources.store is None
    resources.use_test_memory()
    await resources.initialize()
    assert resources.backend == "memory"


@pytest.mark.asyncio
async def test_workspace_result_journal_closes_side_effect_checkpoint_crash_window():
    calls = []
    registry, store = ToolRegistry(), InMemoryStore()
    async def mutation(args, context):
        calls.append(context.tool_call_id)
        return {"candidate_version": {"id": "candidate", "status": "pending"}}
    registry.register(ToolSpec(name="mutation", description="mutation", args_schema=EmptyArgs,
        handler=mutation, tags=("workspace",), read_only=False, retryable=False))
    runtime = AgentRuntime(model=Model(), tools=registry, store=store, checkpointer=InMemorySaver())
    state = {"thread_data": {"user_id": "u", "thread_id": "t"},
        "control": {"run_id": "r", "project_id": "p", "task_authorized": True}}
    call = {"id": "call", "name": "mutation", "args": {}}
    first = await runtime._execute_tool_call(call, state, [], [], [], runtime._governance(state), decision=None)
    restarted = AgentRuntime(model=Model(), tools=registry, store=store, checkpointer=InMemorySaver())
    second = await restarted._execute_tool_call(call, state, [], [], [], restarted._governance(state), decision=None)
    assert calls == ["call"]
    assert first[0] == second[0]
    await store.aput(("u", "tool-execution", "r"), "call", {"status": "started", "tool_name": "mutation", "arguments": {}})
    with pytest.raises(RuntimeError, match="will not be replayed"):
        await restarted._execute_tool_call(call, state, [], [], [], restarted._governance(state), decision=None)
    assert calls == ["call"]


@pytest.mark.asyncio
async def test_delivery_and_memory_failure_preserve_completed_result(monkeypatch):
    from app.agent.runtime import run_manager as module
    from app.agent.memory.updates import notes_service
    current = SimpleNamespace(id="r", user_id="u", status="running", input_json={}, state_json={},
        artifact_id=None, output_json=None, delivery_status="pending")
    @asynccontextmanager
    async def sessions():
        yield SimpleNamespace()
    async def get(*args, **kwargs):
        return current
    async def update(session, run_id, **kwargs):
        for name, value in kwargs.items():
            setattr(current, {"state": "state_json", "output": "output_json"}.get(name, name), value)
        return current
    async def failed(*args, **kwargs):
        raise RuntimeError("temporarily offline")
    async def event(*args, **kwargs):
        pass
    monkeypatch.setattr(module, "session_scope", sessions)
    monkeypatch.setattr(module.conversation_repository, "get_run_for_update", get)
    async def transition(session, run_id, event, **kwargs):
        from app.agent.state.definitions import RunEvent
        assert event == RunEvent.COMPLETE
        current.status = "completed"
        return current
    monkeypatch.setattr(module.conversation_repository, "transition_run", transition)
    monkeypatch.setattr(module.conversation_repository, "update_run", update)
    monkeypatch.setattr(notes_service, "reconcile_run", failed)
    manager = module.RunManager(AgentRuntime(model=Model(), tools=ToolRegistry(), checkpointer=InMemorySaver()))
    monkeypatch.setattr(manager, "_deliver", failed)
    monkeypatch.setattr(manager, "_emit_run_event", event)
    await manager._complete("r", "t", {"final_answer": {"summary": "completed draft"}})
    assert current.status == "completed"
    assert current.output_json["summary"] == "completed draft"
    assert current.delivery_status == "pending"


@pytest.mark.asyncio
async def test_recovery_does_not_requeue_run_that_completed_after_scan(monkeypatch):
    from app.agent.runtime import run_manager as module
    from datetime import datetime, timezone, timedelta
    stale = SimpleNamespace(id="r", thread_id="t", status="running", updated_at=datetime.now(timezone.utc)-timedelta(hours=1))
    completed = SimpleNamespace(**{**vars(stale), "status": "completed"})
    class Results:
        def scalars(self):
            return self
        def all(self):
            return [stale]
    @asynccontextmanager
    async def sessions():
        async def execute(*args):
            return Results()
        yield SimpleNamespace(execute=execute)
    @asynccontextmanager
    async def lock(*args):
        yield True
    async def get(*args):
        return completed
    from unittest.mock import AsyncMock
    publisher, updater = AsyncMock(), AsyncMock()
    monkeypatch.setattr(module, "session_scope", sessions)
    monkeypatch.setattr(module, "schedule", publisher)
    monkeypatch.setattr(module.conversation_repository, "get_run", get)
    monkeypatch.setattr(module.conversation_repository, "update_run", updater)
    manager = module.RunManager(AgentRuntime(model=Model(), tools=ToolRegistry(), checkpointer=InMemorySaver()))
    monkeypatch.setattr(manager, "_execution_lock", lock)
    assert await manager.reconcile_stale_runs() == {"reconciled": 0, "requeued": 0}
    publisher.assert_not_awaited()
    updater.assert_not_awaited()
