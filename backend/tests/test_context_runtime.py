"""Offline graph integration, recovery and compatibility contracts."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt
from pydantic import BaseModel

from app.config import settings
from app.agent.context.integration import restore_branch_state
from app.agent.runtime.core import AgentRuntime
from app.agent.state import AgentState
from app.agent.tools.capabilities import ToolRegistry, ToolSpec


class History:
    def __init__(self, *, ready_tools=True):
        self.ready_tools = ready_tools
        self.projections = []

    async def governance_scope(self, user_id, thread_id, messages):
        return {"governance_revision": "g1", "blocked_message_ids": []}

    async def project_messages(self, **kwargs):
        self.projections.append(kwargs)
        return {"refs": {message.id: "ref:" + message.id for message in kwargs["messages"]
            if message.id and not isinstance(message, SystemMessage)
            and (self.ready_tools or not isinstance(message, ToolMessage))}, "coverage": {"complete": True}}


class Model:
    def __init__(self, *, fail_answer=False, tools=False):
        self.summary_calls = 0
        self.answer_calls = 0
        self.fail_answer = fail_answer
        self.tools = tools

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        if str(messages[0].content).startswith("Summarize these"):
            self.summary_calls += 1
            source = json.loads(messages[-1].content)
            return AIMessage(content=json.dumps({"goal": "Research task", "constraints": [], "corrections": [],
                "conclusions": ["verified historical outcome"], "completed": [], "todos": [],
                "evidence_refs": [item["ref"] for item in source["sources"]],
                "source_message_ids": source["source_message_ids"]}),
                usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})
        if str(messages[0].content).startswith("Classify this"):
            return AIMessage(content='{"label":"main_task","confidence":1}')
        self.answer_calls += 1
        if self.fail_answer:
            raise RuntimeError("controlled answer crash")
        if self.tools and not any(isinstance(message, ToolMessage) for message in messages):
            return AIMessage(content="", tool_calls=[{"name": "write_once", "args": {}, "id": "write1"}])
        return AIMessage(content='{"summary":"done","claims":[],"citations":[]}')


@pytest.fixture
def context_enabled(monkeypatch):
    monkeypatch.setattr(settings, "context_management_enabled", True)
    monkeypatch.setattr(settings, "agent_context_char_budget", 100_000)
    monkeypatch.setattr(settings, "context_work_budget", 64_000)
    monkeypatch.setattr(settings, "context_tokenizer_encoding", None)
    history = History()
    monkeypatch.setattr("app.agent.context.history.history_service", history)
    return history


def runtime(model, saver=None, tools=None):
    return AgentRuntime(model=model, tools=tools or ToolRegistry(), checkpointer=saver or InMemorySaver(), store=InMemoryStore())


@pytest.mark.asyncio
async def test_answer_reference_repair_survives_governed_preparation(context_enabled):
    from test_phase22_runtime import runtime_for, invoke, lookup_call
    from test_answer_references import output
    instance, _ = runtime_for([lookup_call(), output("结果 [p06]"), output("结果 [ev-1]")])
    result = await invoke(instance)
    assert result["validation"]["valid"]
    assert result["control"]["answer_format_corrections"] == 1
    assert not instance._allowed_tools(result["control"])
    instance.model.responses.append(output("继续"))
    await instance.invoke(run_id="next", thread_id="research-thread", user_id="user", goal="继续下一题",
        research_options={})
    assert not any(str(m.id).endswith(":answer-format") for m in instance.model.messages[-1])


@pytest.mark.asyncio
async def test_preparation_committed_before_answer_and_reused_after_crash(context_enabled, monkeypatch):
    import app.agent.context.integration as integration
    monkeypatch.setattr(integration, "explicit_token_counter", lambda *args, **kwargs: lambda text: len(text) // 4)
    monkeypatch.setattr(settings, "context_work_budget", 14_000)
    model, saver = Model(fail_answer=True), InMemorySaver()
    agent = runtime(model, saver)
    original = []
    for index in range(8):
        original.extend([HumanMessage(id=f"u{index}", content=f"必须保持任务步骤{index}"),
                         AIMessage(id=f"a{index}", content="verified " + "x" * 8000)])
    await agent.graph.aupdate_state(agent._config("t"), {"messages": original,
        "control": {"run_id": "old", "status": "completed"}, "final_answer": {"summary": "old"}}, as_node="finalize")
    with pytest.raises(RuntimeError, match="controlled answer crash"):
        await agent.invoke(run_id="r", user_id="u", thread_id="t", goal="必须继续主任务")
    snapshot = await agent.graph.aget_state(agent._config("t"))
    assert snapshot.next == ("model",)
    assert snapshot.values["context_state"]["summary_version"] > 0
    assert len(snapshot.values["messages"]) >= len(original) + 1
    calls = model.summary_calls
    model.fail_answer = False
    replacement = runtime(model, saver)
    result = await replacement.invoke(run_id="r", user_id="u", thread_id="t", goal="must not add this twice")
    assert result["final_answer"]["summary"] == "done"
    assert model.summary_calls == calls
    assert sum(message.id == "r:user" for message in result["messages"]) == 1


@pytest.mark.asyncio
async def test_hard_pause_resumes_same_run_without_replaying_write(context_enabled, monkeypatch):
    context_enabled.ready_tools = False
    monkeypatch.setattr(settings, "context_work_budget", 3000)
    writes = []
    class Args(BaseModel):
        pass
    async def write(args, context):
        writes.append(context.run_id)
        return {"body": "x" * 9000}
    tools = ToolRegistry()
    tools.register(ToolSpec(name="write_once", description="Write once", args_schema=Args,
        handler=write, read_only=False, idempotent=True))
    agent = runtime(Model(tools=True), tools=tools)
    result = await agent.invoke(run_id="r", user_id="u", thread_id="t", goal="perform write")
    assert result["__interrupt__"][0].value["type"] == "context_recovery"
    assert writes == ["r"]
    snapshot = await agent.graph.aget_state(agent._config("t"))
    assert snapshot.values["context_state"]["recoverable_error"]
    monkeypatch.setattr(settings, "context_work_budget", 64_000)
    restored = runtime(agent.model, agent.checkpointer, tools)
    result = await restored.resume(run_id="r", thread_id="t", resume={"type": "context_recovery"})
    assert result["final_answer"]["summary"] == "done"
    assert writes == ["r"]


@pytest.mark.asyncio
async def test_manual_compaction_has_no_user_or_answer_message_and_no_business_calls(context_enabled):
    model = Model()
    agent = runtime(model)
    result = await agent.invoke(run_id="maintenance", user_id="u", thread_id="t", goal="整理上下文", context_manual=True)
    assert result["final_answer"]["summary"] == "无需整理。"
    assert not any(isinstance(message, (HumanMessage, AIMessage, ToolMessage)) for message in result["messages"])
    assert model.answer_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["agent", "tools", "approval"])
async def test_old_checkpoint_continues_at_model_tools_or_pause_without_new_input(context_enabled, position):
    saver = InMemorySaver()
    builder = StateGraph(AgentState)
    async def old_agent(state):
        return {}
    async def old_pause(state):
        interrupt({"type": "approval", "tool_calls": []})
        return {}
    for node in ("seed", "agent", "tools", "approval"):
        builder.add_node(node, old_pause if node == "approval" else old_agent)
    builder.add_edge(START, "seed")
    builder.add_edge("seed", position)
    builder.add_edge("agent", END)
    builder.add_edge("tools", END)
    builder.add_edge("approval", END)
    old = builder.compile(checkpointer=saver, interrupt_before=[position] if position != "approval" else [])
    agent = runtime(Model(), saver)
    state = {"messages": [HumanMessage(id="r:user", content="继续任务")], "thread_data": {"user_id": "u", "thread_id": "t"},
        "control": {"run_id": "r", "status": "running"}, "pending_tool_calls": [], "final_answer": None}
    await old.ainvoke(state, agent._config("t"))
    if position == "approval":
        result = await agent.resume(run_id="r", thread_id="t", resume={"approved": False})
    else:
        result = await agent.invoke(run_id="r", user_id="u", thread_id="t", goal="must not duplicate")
    assert result["final_answer"]["summary"] == "done"
    assert sum(isinstance(message, HumanMessage) for message in result["messages"]) == 1


def test_branch_restore_idempotency_and_source_visibility():
    original = {"branches": [{"id": "b", "turn_id": "b", "message_ids": ["u", "a"], "status": "excluded"}],
        "covered_message_ids": ["u", "a"], "source_hashes": {"u": "hash"}, "summary": {"goal": "old"}}
    result = restore_branch_state(original, "b", "key")
    assert result["branches"][0]["status"] == "restored"
    assert result["covered_message_ids"] == [] and "summary" not in result
    assert original["branches"][0]["status"] == "excluded"
    assert restore_branch_state(result, "b", "key") == result
    with pytest.raises(ValueError, match="different branch"):
        restore_branch_state(result, "other", "key")


@pytest.mark.asyncio
async def test_model_checkpoint_revalidates_governance_before_resuming(context_enabled):
    model, saver = Model(fail_answer=True), InMemorySaver()
    agent = runtime(model, saver)
    await agent.graph.aupdate_state(agent._config("t"), {"messages": [
        HumanMessage(id="old:user", content="forgotten phrase"), AIMessage(id="old:answer", content="forgotten echo"),
        SystemMessage(id="old:review-required:1", content="forgotten phrase in legacy child review prompt")],
        "control": {"run_id": "old"}, "final_answer": {"summary": "old"}}, as_node="finalize")
    with pytest.raises(RuntimeError):
        await agent.invoke(run_id="r", user_id="u", thread_id="t", goal="继续当前任务")
    async def changed(*args, **kwargs):
        return {"governance_revision": "g2", "blocked_message_ids": ["old:user"]}
    context_enabled.governance_scope = changed
    model.fail_answer = False
    result = await runtime(model, saver).invoke(run_id="r", user_id="u", thread_id="t", goal="ignored")
    assert result["context_state"]["governance_revision"] == "g2"
    assert "forgotten phrase" not in str([message.content for message in result["context_input"]])
    assert "forgotten echo" not in str([message.content for message in result["context_input"]])
    assert "forgotten phrase" in str([message.content for message in result["messages"]])


@pytest.mark.asyncio
async def test_auxiliary_calls_respect_run_budget_without_losing_completed_result():
    from app.agent.context.integration import BudgetedContextModel
    from app.agent.governance import Governance, RunBudget
    class Auxiliary:
        calls = 0
        async def ainvoke(self, messages):
            self.calls += 1
            return AIMessage(content="completed", usage_metadata={"input_tokens": 40, "output_tokens": 10, "total_tokens": 50})
    model = Auxiliary()
    governance = Governance(budget=RunBudget(max_tokens=30))
    guarded = BudgetedContextModel(model, governance)
    response = await guarded.ainvoke([HumanMessage(content="classify")])
    assert response.content == "completed"
    assert governance.budget.tokens == 50
    with pytest.raises(RuntimeError, match="max_tokens"):
        await guarded.ainvoke([HumanMessage(content="another classify")])
    assert model.calls == 1


@pytest.mark.asyncio
async def test_streaming_usage_is_calibrated_and_missing_cache_stays_unknown(context_enabled):
    from langchain_core.messages import AIMessageChunk
    class StreamModel:
        async def astream(self, messages):
            yield AIMessageChunk(content='{"summary":"streamed","claims":[],"citations":[]}')
            yield AIMessageChunk(content="", usage_metadata={"input_tokens": 1000, "output_tokens": 20, "total_tokens": 1020})
    result = await runtime(StreamModel()).invoke(run_id="r", user_id="u", thread_id="t", goal="stream")
    usage = result["context_state"]["usage"]["answer"]
    assert result["final_answer"]["summary"] == "streamed"
    assert usage["input_tokens"] == 1000 and usage["total_tokens"] == 1020
    assert usage["cache_hit_tokens"] is None and usage["cost"] is None
    assert result["budget_state"]["tokens"] == 1020


@pytest.mark.asyncio
async def test_auxiliary_budget_stops_many_old_classifications(context_enabled):
    from app.agent.context.engine import ContextEngine
    from app.agent.context.integration import BudgetedContextModel
    from app.agent.governance import Governance, RunBudget
    class Classifier:
        calls = 0
        async def ainvoke(self, messages):
            self.calls += 1
            return AIMessage(content='{"label":"uncertain","confidence":0}',
                usage_metadata={"input_tokens": 40, "output_tokens": 10, "total_tokens": 50})
    model = Classifier()
    guarded = BudgetedContextModel(model, Governance(budget=RunBudget(max_tokens=30)))
    original = []
    for index in range(20):
        original.extend([HumanMessage(id=f"u{index}", content=f"unrelated topic{index}"),
                         AIMessage(id=f"a{index}", content="complete")])
    original.append(HumanMessage(id="current", content="new question"))
    from app.agent.context.budget import AuxiliaryBudgetExceeded
    with pytest.raises(AuxiliaryBudgetExceeded) as stopped:
        await ContextEngine(model=guarded, similarity=lambda *_: 0).prepare(original)
    state = stopped.value.context_state
    assert model.calls == 1
    assert state["usage"]["branch_classification"]["calls"] == 1
    assert not state.get("branches")


@pytest.mark.asyncio
async def test_identical_tool_bodies_reuse_bytes_while_receipts_stay_distinct(context_enabled, monkeypatch):
    monkeypatch.setattr(settings, "agent_context_char_budget", 4000)
    stored = []
    async def persist(**kwargs):
        stored.append(kwargs)
        return {"artifact_id": kwargs["tool_call_id"]}
    monkeypatch.setattr("app.agent.runtime.tool_results.persist_tool_result", persist)
    class Args(BaseModel):
        pass
    async def handler(args, context):
        return {"result": "x" * 5000}
    tools = ToolRegistry()
    tools.register(ToolSpec(name="lookup", description="lookup", args_schema=Args, handler=handler))
    class TwoCalls(Model):
        async def ainvoke(self, messages):
            if not any(isinstance(message, ToolMessage) for message in messages):
                return AIMessage(content="", tool_calls=[{"name": "lookup", "args": {}, "id": value} for value in ("c1", "c2")])
            return await super().ainvoke(messages)
    result = await runtime(TwoCalls(), tools=tools).invoke(run_id="r", user_id="u", thread_id="t", goal="lookup")
    assert len(stored) == 2 and stored[0]["content"] == stored[1]["content"]
    assert stored[0]["tool_call_id"] != stored[1]["tool_call_id"]
    assert result["receipts"][0]["id"] != result["receipts"][1]["id"]
