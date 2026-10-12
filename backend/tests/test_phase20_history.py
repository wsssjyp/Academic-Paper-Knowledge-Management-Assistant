from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agent.memory.context import ContextBudgetExceeded, build_context_view, build_model_context
from app.agent.memory.history import HistoryReader
from app.agent.runtime.core import AgentRuntime
from app.agent.state import AgentState
from app.agent.tools.capabilities import ToolRegistry


def stored_records(saver: InMemorySaver) -> Any:
    # InMemorySaver uses defaultdict lookups even for reads. Empty cache keys
    # are not checkpoint records or pending writes.
    return deepcopy((
        {(thread, ns): records for thread, namespaces in saver.storage.items() for ns, records in namespaces.items() if records},
        {key: writes for key, writes in saver.writes.items() if writes},
    ))


class ScriptedModel:
    def __init__(self) -> None:
        self.calls = 0

    def bind_tools(self, tools: list[Any]) -> Any:
        return self

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.calls += 1
        return AIMessage(id=f"answer-{self.calls}", content='{"summary":"done","claims":[],"citations":[]}')


@pytest.mark.asyncio
async def test_actual_runtime_checkpoint_and_stable_pagination_are_read_only(monkeypatch: Any) -> None:
    saver = InMemorySaver()
    model = ScriptedModel()
    runtime = AgentRuntime(model=model, tools=ToolRegistry(), checkpointer=saver)
    await runtime.invoke(run_id="run-a", thread_id="conversation", user_id="user", goal="first")
    # Before the phase-20 runtime migration, the graph config uses run_id.
    key = "conversation" if await saver.aget_tuple({"configurable": {"thread_id": "conversation"}}) else "run-a"
    reader = HistoryReader(saver)
    first = await reader.page(key, limit=1)
    assert first["messages"][0]["role"] == "user"
    assert first["next_cursor"]
    await runtime.invoke(run_id="run-b", thread_id="conversation", user_id="user", goal="second")
    calls = model.calls
    before = stored_records(saver)
    async def forbidden_write(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("history attempted a checkpoint write")
    monkeypatch.setattr(saver, "aput", forbidden_write)
    monkeypatch.setattr(saver, "aput_writes", forbidden_write)
    monkeypatch.setattr(saver, "adelete_thread", forbidden_write)
    second = await reader.page(key, cursor=first["next_cursor"], limit=1)
    state = await reader.state(key)
    assert second["checkpoint_id"] == first["checkpoint_id"]
    assert second["messages"][0]["role"] == "assistant"
    assert state["control"]["status"] == "completed"
    assert model.calls == calls
    assert stored_records(saver) == before
    assert all(not hasattr(reader, name) for name in ("invoke", "stream", "resume", "update_state"))
    with pytest.raises(ValueError):
        await reader.page("other-thread", cursor=first["next_cursor"])


@pytest.mark.asyncio
async def test_pending_success_writes_and_failed_task_are_not_duplicated() -> None:
    saver = InMemorySaver()
    builder = StateGraph(AgentState)

    async def success(state: Any) -> dict:
        return {"messages": [AIMessage(id="pending-answer", content="saved result")]}

    async def fail(state: Any) -> dict:
        raise RuntimeError("simulated private error secret")

    builder.add_node("success", success)
    builder.add_node("fail", fail)
    builder.add_edge(START, "success")
    builder.add_edge(START, "fail")
    builder.add_edge("success", END)
    builder.add_edge("fail", END)
    graph = builder.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": "pending"}}
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"messages": [HumanMessage(id="user", content="go")]}, config)
    native = await graph.aget_state(config)
    saved = await saver.aget_tuple(config)
    assert saved.pending_writes
    before = stored_records(saver)
    reader = HistoryReader(saver)
    page = await reader.page("pending")
    state = await reader.state("pending")
    assert [m["id"] for m in page["messages"]].count("pending-answer") == 1
    assert state["next"] == list(native.next)
    assert {t["id"] for t in state["tasks"]} == {t.id for t in native.tasks}
    assert next(t for t in state["tasks"] if t["name"] == "fail")["status"] == "failed"
    assert "private" not in str(state)
    assert stored_records(saver) == before


@pytest.mark.asyncio
async def test_nested_subgraph_namespace_and_interrupt() -> None:
    saver = InMemorySaver()
    child = StateGraph(AgentState)

    def approval(state: Any) -> dict:
        interrupt({"type": "approval", "message": "confirm", "api_key": "hidden"})
        return {}

    child.add_node("approval", approval)
    child.add_edge(START, "approval")
    child.add_edge("approval", END)
    parent = StateGraph(AgentState)
    parent.add_node("researcher", child.compile())
    parent.add_edge(START, "researcher")
    parent.add_edge("researcher", END)
    graph = parent.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": "nested"}}
    await graph.ainvoke({"messages": [HumanMessage(id="human", content="research")]}, config)
    native = await graph.aget_state(config, subgraphs=True)
    reader = HistoryReader(saver)
    before = stored_records(saver)
    state = await reader.state("nested")
    assert state["next"] == list(native.next)
    assert state["interrupts"][0]["id"] == native.interrupts[0].id
    assert state["subagents"][0]["namespace"].startswith("researcher:")
    assert state["subagents"][0]["next"] == ["approval"]
    assert "hidden" not in str(state)
    assert stored_records(saver) == before


@pytest.mark.asyncio
async def test_metadata_allowlist_and_content_blocks() -> None:
    saver = InMemorySaver()
    builder = StateGraph(AgentState)
    builder.add_node("finish", lambda _: {})
    builder.add_edge(START, "finish")
    builder.add_edge("finish", END)
    graph = builder.compile(checkpointer=saver)
    await graph.ainvoke({"messages": [
        SystemMessage(id="runtime-context", content="private runtime"),
        HumanMessage(id="u", content=[{"type": "text", "text": "hello"}], additional_kwargs={"run_id": "r", "api_key": "hidden", "internal": "hidden"}),
        AIMessage(id="a", content="", tool_calls=[{"id": "call", "name": "lookup", "args": {"query": "paper", "authorization": "hidden"}}]),
        ToolMessage(id="t", content="result", tool_call_id="call", artifact={"result_ref": "artifact:1", "password": "hidden"}),
    ]}, {"configurable": {"thread_id": "blocks"}})
    page = await HistoryReader(saver).page("blocks")
    assert len(page["messages"]) == 3
    assert page["messages"][0]["content"][0]["text"] == "hello"
    assert page["messages"][0]["metadata"] == {"run_id": "r"}
    assert page["messages"][-1]["tool_call_id"] == "call"
    assert "hidden" not in str(page)


def test_context_budget_preserves_current_tool_group_and_full_checkpoint_history() -> None:
    messages = [
        HumanMessage(id="old", content="old" * 1000), AIMessage(id="old-answer", content="answer"),
        HumanMessage(id="current", content="current constraint"),
        AIMessage(id="call", content="", tool_calls=[{"id": "tool-1", "name": "lookup", "args": {}}]),
        ToolMessage(id="result", content="data" * 1000, tool_call_id="tool-1", artifact={"result_ref": "artifact:result"}),
    ]
    original = deepcopy(messages)
    view = build_context_view(messages, char_budget=800)
    assert [m.id for m in view] == ["current", "call", "result"]
    assert "artifact:result" in view[-1].content
    assert messages == original
    with pytest.raises(ContextBudgetExceeded):
        build_context_view([HumanMessage(content="x" * 1000)], char_budget=500)


@pytest.mark.asyncio
async def test_summary_failure_keeps_previous_summary_and_coverage() -> None:
    class FailingModel:
        async def ainvoke(self, messages: Any) -> Any:
            raise RuntimeError("offline")
    memory = {"summary": "previous facts", "summary_last_message_id": "covered", "summary_version": 2}
    messages = [HumanMessage(id="covered", content="covered"), HumanMessage(id="old", content="older" * 300), HumanMessage(id="current", content="new")]
    _, delta = await build_model_context(messages, memory, FailingModel(), budget=700)
    assert "summary" not in delta
    assert delta["summary_error"]
    assert memory["summary"] == "previous facts"


@pytest.mark.asyncio
async def test_summary_has_bounded_incremental_batches() -> None:
    class Summarizer:
        def __init__(self) -> None:
            self.inputs: list[Any] = []
        async def ainvoke(self, messages: Any) -> Any:
            self.inputs.append(messages)
            return AIMessage(content="prior user constraints and completed work")
    messages = [HumanMessage(id=f"turn-{i}", content="constraint " * 20) for i in range(30)]
    model = Summarizer()
    _, delta = await build_model_context(messages, {}, model, budget=900, checkpoint_id="cp-1")
    assert 1 <= len(model.inputs) <= 3
    assert delta["summary_last_message_id"] != "turn-29"
    assert delta["summary_checkpoint_id"] == "cp-1"
    assert delta["summary_pending_source_ids"]
    assert all(sum(len(str(m.content)) + 48 for m in batch) <= 900 for batch in model.inputs)


@pytest.mark.asyncio
async def test_stable_runtime_child_namespace_is_read_from_parent_reference() -> None:
    from app.agent.subagents.checkpoints import NamespaceSaver
    saver = InMemorySaver()
    child_id = str(uuid5(NAMESPACE_URL, "run:delegate-call:child"))
    namespace = f"subagent:{child_id}"
    child_runtime = AgentRuntime(model=ScriptedModel(), tools=ToolRegistry(), checkpointer=NamespaceSaver(saver, namespace))
    await child_runtime.invoke(run_id=child_id, thread_id="thread", user_id="user", goal="child task")
    parent = StateGraph(AgentState)
    parent.add_node("finish", lambda _: {})
    parent.add_edge(START, "finish")
    parent.add_edge("finish", END)
    graph = parent.compile(checkpointer=saver)
    await graph.ainvoke({"messages": [HumanMessage(id="user", content="delegate")], "control": {"run_id": "run"},
        "subagents": [{"id": child_id, "checkpoint_ns": namespace, "status": "completed", "tool_call_id": "delegate-call"}]},
        {"configurable": {"thread_id": "thread"}})
    state = await HistoryReader(saver).state("thread")
    assert state["subagents"][0]["id"] == child_id
    assert state["subagents"][0]["namespace"] == namespace
    assert state["subagents"][0]["messages"][-1]["role"] == "assistant"
