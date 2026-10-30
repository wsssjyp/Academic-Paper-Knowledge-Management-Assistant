from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent.state import AgentState, GRAPH_VERSION
from app.agent.state.compiler import bind_middleware, validate_definition
from app.agent.state.definitions import (
    MAIN_GRAPH, SUBAGENT_GRAPH, MAIN_MIDDLEWARE, ROUTE_PRIORITY,
    agent_control, invocation_control, route_after_agent, history_definition, require_current_checkpoint,
)
from app.agent.state.types import ConditionalEdge, ControlFacts, GraphDefinition, RouteFacts, CheckpointVersionFacts, RunTransitionConflict


def handlers(definition):
    return {node: lambda state: {} for node in definition.nodes}


def test_main_and_subagent_complete_topology():
    assert GRAPH_VERSION == "agent-state-v1"
    assert AgentState.__name__ == "AgentState"
    for graph in (MAIN_GRAPH, SUBAGENT_GRAPH):
        validate_definition(graph, handlers(graph))
        before = tuple(f"before_{name}" for name in graph.middleware)
        after = tuple(f"after_{name}" for name in graph.middleware)
        front = ("__start__", *before, "context", "agent")
        back = ("validate", *after, "finalize", "__end__")
        assert graph.edges == (*zip(front, front[1:]), ("approval", "tools"), ("context_recovery", "agent"),
                               ("intent_router", "agent"), ("intent_clarification", "agent"),
                               ("intent_recovery", "agent"), *zip(back, back[1:]))
        assert graph.conditional_edges == (
            ConditionalEdge("agent", ("context_recovery", "model", "intent_router", "intent_clarification", "intent_recovery")),
            ConditionalEdge("model", ("approval", "tools", "validate", "agent")),
            ConditionalEdge("tools", ("approval", "tools", "validate", "agent")),
        )
        assert graph.nodes == ("context", "agent", "model", "context_recovery", "tools", "approval", "validate", "finalize",
                               "intent_router", "intent_clarification", "intent_recovery", *before, *after)
    assert MAIN_MIDDLEWARE == ("thread_data", "workspace_task", "uploads", "memory", "memory_update", "clarification", "todo")
    assert SUBAGENT_GRAPH.middleware == ()
    assert ROUTE_PRIORITY == ("approval", "tools", "validate", "agent")


@pytest.mark.parametrize("approval,pending,final,expected", [
    (True, True, True, "approval"), (False, True, True, "tools"),
    (False, False, True, "validate"), (False, False, False, "agent"),
])
def test_route_priority(approval, pending, final, expected):
    assert route_after_agent(RouteFacts(pending, approval, final)) == expected


def test_control_priorities_and_resume():
    assert agent_control(ControlFacts(final_answer=True, cancellation_requested=True)) == "already_answered"
    assert agent_control(ControlFacts(cancellation_requested=True, needs_clarification=True)) == "cancelled"
    assert agent_control(ControlFacts(needs_clarification=True, workspace_task=True)) == "clarification"
    assert agent_control(ControlFacts(workspace_task=True)) == "unauthorized"
    assert agent_control(ControlFacts(workspace_task=True, task_authorized=True)) == "execute"
    assert invocation_control(ControlFacts(same_run=True, pending=True, interrupted=True)) == "require_resume"
    assert invocation_control(ControlFacts(same_run=True, pending=True)) == "continue"
    assert invocation_control(ControlFacts(same_run=True, final_answer=True)) == "return_saved"
    assert invocation_control(ControlFacts(pending=True)) == "unfinished"
    assert invocation_control(ControlFacts()) == "start"


@pytest.mark.parametrize("kind", ["missing", "duplicate", "unknown", "unreachable", "nonterminal", "illegal", "conditional"])
def test_compiler_rejects_invalid_definitions(kind):
    graph = SUBAGENT_GRAPH
    bindings = handlers(graph)
    if kind == "missing":
        bindings.pop("agent")
    elif kind == "duplicate":
        graph = replace(graph, nodes=(*graph.nodes, "agent"))
    elif kind == "unknown":
        graph = replace(graph, edges=(*graph.edges, ("finalize", "unknown")))
    elif kind == "unreachable":
        graph = replace(graph, nodes=(*graph.nodes, "isolated"))
        bindings["isolated"] = lambda state: {}
    elif kind == "nonterminal":
        graph = replace(graph, nodes=(*graph.nodes, "trap"), edges=(*graph.edges, ("context", "trap"), ("trap", "trap")))
        bindings["trap"] = lambda state: {}
    elif kind == "illegal":
        bindings["injected"] = lambda state: {}
    elif kind == "conditional":
        graph = replace(graph, conditional_edges=(*graph.conditional_edges, ConditionalEdge("__start__", ("context",))))
    with pytest.raises(ValueError):
        validate_definition(graph, bindings)


def test_middleware_rejects_injection_and_reordering():
    async def hook(state):
        return {}
    bindings = {name: SimpleNamespace(name=name, before_agent=hook, after_agent=hook) for name in MAIN_MIDDLEWARE}
    assert list(bind_middleware(MAIN_GRAPH, bindings)) == list(MAIN_MIDDLEWARE)
    with pytest.raises(ValueError, match="order"):
        bind_middleware(MAIN_GRAPH, list(reversed(list(bindings.values()))))
    with pytest.raises(ValueError, match="Missing"):
        bind_middleware(MAIN_GRAPH, {"injected": SimpleNamespace(name="injected")})
    with pytest.raises(ValueError):
        bind_middleware(SUBAGENT_GRAPH, bindings)


def test_history_template_and_no_runtime_edge_assembly():
    graph = history_definition(("approval", "before_memory"))
    assert graph.edges == (("__start__", "approval"), ("approval", "__end__"),
                           ("__start__", "before_memory"), ("before_memory", "__end__"))
    validate_definition(graph, handlers(graph))
    root = Path(__file__).parents[1] / "app" / "agent"
    for file in (root / "runtime/core.py", root / "memory/history.py", root / "subagents/executor.py"):
        source = file.read_text(encoding="utf-8")
        assert ".add_edge(" not in source and ".add_conditional_edges(" not in source
        assert "def _route_after_agent" not in source


@pytest.mark.asyncio
async def test_main_middleware_hooks_have_stable_ids_and_same_order():
    from langchain_core.messages import AIMessage
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    seen = []
    class Middleware:
        def __init__(self, name):
            self.name = name
        async def before_agent(self, state):
            seen.append(("before", self.name))
            return {}
        async def after_agent(self, state):
            seen.append(("after", self.name))
            return {}
    class Model:
        async def ainvoke(self, messages):
            return AIMessage(content='{"summary":"done","claims":[],"citations":[]}')
    runtime = AgentRuntime(model=Model(), tools=ToolRegistry(), graph_kind="main",
        middleware={name: Middleware(name) for name in reversed(MAIN_MIDDLEWARE)})
    await runtime.invoke(run_id="r", user_id="u", thread_id="t", goal="test")
    assert seen == [("before", name) for name in MAIN_MIDDLEWARE] + [("after", name) for name in MAIN_MIDDLEWARE]
    assert set(runtime.graph.nodes) - {"__start__"} == set(MAIN_GRAPH.nodes)


@pytest.mark.parametrize("version", ["legacy", "phase20-v1", "unknown", None])
def test_checkpoint_guard_rejects_old_unknown_and_missing_versions(version):
    with pytest.raises(RunTransitionConflict, match="graph version"):
        require_current_checkpoint(CheckpointVersionFacts(True, version))
    require_current_checkpoint(CheckpointVersionFacts())
    require_current_checkpoint(CheckpointVersionFacts(True, GRAPH_VERSION))


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["legacy", "phase20-v1", "unknown", None])
async def test_old_checkpoint_cannot_execute_resume_or_mutate(version):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    from app.agent.memory.history import HistoryReader
    class Model:
        async def ainvoke(self, messages):
            raise AssertionError("incompatible checkpoint reached the model")
    saver = InMemorySaver()
    builder = StateGraph(AgentState)
    def approval(state):
        interrupt({"type": "approval"})
        return {}
    builder.add_node("approval", approval)
    builder.add_edge(START, "approval")
    builder.add_edge("approval", END)
    graph = builder.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": "old"}}
    if version is not None:
        config["configurable"]["graph_version"] = version
    await graph.ainvoke({"control": {"run_id": "r"}}, config)
    saved = await saver.aget_tuple(config)
    runtime = AgentRuntime(model=Model(), tools=ToolRegistry(), checkpointer=saver)
    with pytest.raises(ValueError, match="graph version"):
        await runtime.invoke(run_id="r", thread_id="old", user_id="u", goal="continue")
    with pytest.raises(ValueError, match="graph version"):
        await runtime.resume(run_id="r", thread_id="old", resume=True)
    with pytest.raises(ValueError, match="graph version"):
        await runtime.request_cancel("r", thread_id="old")
    after = await saver.aget_tuple(config)
    assert after.checkpoint == saved.checkpoint and after.pending_writes == saved.pending_writes
    # The isolated inert reader retains its diagnostic read-only capability.
    state = await HistoryReader(saver).state("old")
    assert state["interrupts"] and state["control"]["run_id"] == "r"


@pytest.mark.asyncio
async def test_child_checkpoint_version_guard_checks_child_namespace():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from app.agent.runtime.core import AgentRuntime
    from app.agent.subagents.executor import SubagentExecutor, SubagentArgs
    from app.agent.tools.capabilities import ToolRegistry, ToolContext
    from uuid import NAMESPACE_URL, uuid5
    class Model:
        async def ainvoke(self, messages):
            raise AssertionError("legacy child checkpoint reached model")
    saver = InMemorySaver()
    child_id = str(uuid5(NAMESPACE_URL, "parent:call:child"))
    graph = StateGraph(AgentState)
    graph.add_node("finalize", lambda state: {})
    graph.add_edge(START, "finalize")
    graph.add_edge("finalize", END)
    await graph.compile(checkpointer=saver).ainvoke({"control": {"run_id": child_id}},
        {"configurable": {"thread_id": "thread", "checkpoint_ns": f"subagent:{child_id}", "graph_version": "phase20-v1"}})
    # LangGraph resets top-level namespaces; move its exact saved tuple through
    # the same NamespaceSaver used by the production child executor.
    from app.agent.subagents.checkpoints import NamespaceSaver
    saved = await saver.aget_tuple({"configurable": {"thread_id": "thread"}})
    scoped = NamespaceSaver(saver, f"subagent:{child_id}")
    await scoped.aput({"configurable": {"thread_id": "thread"}}, saved.checkpoint, saved.metadata, {})
    parent = AgentRuntime(model=Model(), tools=ToolRegistry(), checkpointer=saver)
    with pytest.raises(ValueError, match="graph version"):
        await SubagentExecutor(parent).run(SubagentArgs(goal="read"),
            ToolContext(run_id="parent", thread_id="thread", user_id="u", tool_call_id="call"))
