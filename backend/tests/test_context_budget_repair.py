"""Run allowance stops and bounded projections preserve authoritative history."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.context.budget import ContextPolicy
from app.agent.context.engine import ContextEngine
from app.agent.context.integration import BudgetedContextModel
from app.agent.governance import Governance, RunBudget
from app.reliability.errors import classify


@pytest.mark.asyncio
async def test_summary_run_budget_is_not_a_recoverable_input_overflow():
    class NeverCalled:
        async def ainvoke(self, messages):
            raise AssertionError("provider must not be called")
    history = []
    for i in range(8):
        history.extend([HumanMessage(id=f"u{i}", content="实验必须保留约束"),
                        AIMessage(id=f"a{i}", content="x" * 5000)])
    engine = ContextEngine(model=BudgetedContextModel(NeverCalled(), Governance(budget=RunBudget(max_iterations=0))))
    with pytest.raises(RuntimeError) as error:
        await engine.prepare(history, manual=True)
    assert classify(error.value).code == "iterations_budget_exhausted"
    assert hasattr(error.value, "context_state")
    assert "recoverable_error" not in error.value.context_state


@pytest.mark.asyncio
async def test_classification_run_budget_is_not_silently_uncertain():
    from app.agent.context.branches import split_turns, project_branches
    from app.reliability.errors import BudgetExceeded
    _, turns = split_turns([HumanMessage(id="u0", content="anchor"), AIMessage(id="a0", content="done"),
                           HumanMessage(id="u1", content="旧话题"), AIMessage(id="a1", content="answer"),
                           HumanMessage(id="u2", content="different topic")])
    async def classifier(payload):
        raise BudgetExceeded("tokens", limit=100, used=101)
    with pytest.raises(RuntimeError) as error:
        await project_branches(turns, {}, policy=ContextPolicy(), classifier=classifier, similarity=lambda *_: 0)
    assert classify(error.value).budget["dimension"] == "tokens"
    assert hasattr(error.value, "context_state")


@pytest.mark.asyncio
async def test_many_small_current_turn_tool_bodies_can_be_externalized_without_hiding_turn():
    messages = [HumanMessage(id="user", content="只按原文分析，不改文件")]
    refs = {}
    for i in range(20):
        call_id, mid = f"c{i}", f"t{i}"
        messages.extend([AIMessage(id=f"m{i}", content="", tool_calls=[{"id": call_id, "name": "query_subagents", "args": {}}]),
                         ToolMessage(id=mid, tool_call_id=call_id, content="result " + "z" * 600)])
        refs[mid] = "history:" + mid
    _, state = await ContextEngine().prepare(messages, policy=ContextPolicy(work_budget=8000),
        scope={"ready_message_ids": list(refs), "source_refs": refs})
    assert state["budget"]["input_tokens"] < 8000
    assert state["externalized"] and state["retained_turn_ids"] == ["user"]
    assert messages[-1].content == "result " + "z" * 600


@pytest.mark.asyncio
async def test_unpinned_skill_name_is_correctable_without_granting_a_skill():
    from test_phase25_runtime import setup, context
    from app.agent.skills.managed import pin_skills
    runtime, _, _, _ = setup()
    spec = runtime.tools.get("read_subagent_skill")
    ctx = context().model_copy(update={"subtask_id": "child", "specialist_role": "experimenter",
        "skill_pins": pin_skills("experimenter", ["experiment-design"])})
    receipt = await Governance().execute(spec, {"name": "handoff", "path": "references/handoff.md"}, ctx)
    assert receipt.status == "error"
    assert receipt.error_detail.next_action == "correct_arguments"
    assert receipt.error_detail.field_issues[0]["path"] == ["name"]
    assert "experiment-design" in receipt.error_detail.message


@pytest.mark.asyncio
async def test_later_summary_budget_stop_preserves_the_already_completed_batch():
    import json
    from app.reliability.errors import BudgetExceeded
    class Model:
        calls = 0
        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls > 1:
                raise BudgetExceeded("tokens", limit=100, used=101)
            source = json.loads(messages[-1].content)
            return AIMessage(content=json.dumps({"goal": "task", "constraints": [], "corrections": [],
                "conclusions": [], "completed": [], "todos": [], "evidence_refs": [],
                "source_message_ids": source["source_message_ids"]}), usage_metadata={
                    "input_tokens": 90, "output_tokens": 10, "total_tokens": 100})
    messages = []
    for i in range(10):
        messages.extend([HumanMessage(id=f"u{i}", content="实验必须保留约束"), AIMessage(id=f"a{i}", content="z" * 2000)])
    with pytest.raises(RuntimeError) as error:
        await ContextEngine(model=Model()).prepare(messages, manual=True, policy=ContextPolicy(work_budget=6000))
    assert classify(error.value).budget is not None
    assert error.value.context_state["summary_version"] == 1
    assert error.value.context_state["covered_message_ids"]


@pytest.mark.asyncio
async def test_partial_preparation_is_checkpointed_before_budget_failure(monkeypatch):
    from app.agent.runtime.core import AgentRuntime
    from app.agent.tools.capabilities import ToolRegistry
    from app.reliability.errors import BudgetExceeded
    from langgraph.checkpoint.memory import InMemorySaver
    class Model:
        def bind_tools(self, tools):
            return self
        async def ainvoke(self, messages):
            raise AssertionError("no answer call after budget stop")
    async def preparation(runtime, state, **kwargs):
        runtime._governance(state)
        error = BudgetExceeded("tokens", limit=100, used=101)
        error.context_state = {"summary_version": 1, "covered_message_ids": ["old"], "source_hashes": {"old": "known"}}
        raise error
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", preparation)
    runtime = AgentRuntime(model=Model(), tools=ToolRegistry(), middleware=[], checkpointer=InMemorySaver())
    with pytest.raises(BudgetExceeded):
        await runtime.invoke(run_id="run", thread_id="thread", user_id="user", goal="query")
    snapshot = await runtime.graph.aget_state(runtime._config("thread"))
    assert snapshot.values["context_state"]["summary_version"] == 1
    assert snapshot.values["context_state"]["covered_message_ids"] == ["old"]


@pytest.mark.asyncio
async def test_intent_projection_is_reserved_before_context_preparation(monkeypatch):
    from app.config import settings
    from test_phase25_runtime import setup
    from app.agent.runtime.core import _intent_policy_message
    monkeypatch.setattr(settings, "context_management_enabled", True)
    runtime, _, _, _ = setup()
    user = HumanMessage(id="user", content="hello")
    intent = {"status": "recognized", "revision": 1, "decision": {"tasks": []}, "source_message_ids": ["user"]}
    seen = {}
    async def prepare(runtime, state, **kwargs):
        seen.update(kwargs)
        return {"context_input": [user], "context_state": {}}
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", prepare)
    result = await runtime._prepare_context_node({"control": {"run_id": "r", "intent_router_mode": "on"},
        "intent_state": intent, "messages": [user]}, runtime._config("thread"))
    assert seen["reserved_input_tokens"] > 0
    assert result["context_input"][0].content == _intent_policy_message(intent).content
