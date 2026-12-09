"""Offline tests of real graph boundaries; no application services are started."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.agent.intent.contracts import IntentDecision, restrict_tools, validate_plan
from app.agent.intent.router import build_input, source_message_hashes, validate_context
from app.agent.runtime.core import AgentRuntime
from app.agent.state.definitions import interruption_status, route_context
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.events import InMemoryEventSink


class Model:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.inputs = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return await response(messages)
        return response if isinstance(response, AIMessage) else AIMessage(content=json.dumps(response, ensure_ascii=False))


def decision(intent="answer_question", slots=None, **changes):
    value = {"schema_version": "1", "primary_intent": intent, "confidence": .95,
             "tasks": [{"id": "t1", "intent": intent, "slots": slots or {}, "depends_on": []}],
             "relation": "new", "constraints": {"forbidden_actions": [], "notes": []},
             "needs_clarification": False, "missing_slots": [], "questions": []}
    return {**value, **changes}


def call(name, args, identifier="call-1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": identifier, "type": "tool_call"}])


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(settings, "context_management_enabled", False)
    monkeypatch.setattr(settings, "agent_clarification_min_chars", 0)
    monkeypatch.setattr(settings, "intent_router_mode", "off")
    monkeypatch.setattr(settings, "intent_router_cpu_model_path", None)


def runtime(router, *answers, saver=None):
    registry = ToolRegistry()
    class Args(BaseModel):
        task_kind: str
        goal: str
        required_roles: list[str] = []
    async def plan(args, ctx):
        validate_plan(args.model_dump(), ctx.intent_decision)
        return {"plan": args.model_dump()}
    registry.register(ToolSpec(name="plan_research_task", description="Plan", args_schema=Args, handler=plan))
    from app.agent.state.definitions import MAIN_MIDDLEWARE
    async def noop(state):
        return {}
    middleware = {name: SimpleNamespace(name=name, before_agent=noop, after_agent=noop) for name in MAIN_MIDDLEWARE}
    return AgentRuntime(graph_kind="main", tools=registry, intent_model=router, model=Model(*answers),
        middleware=middleware, checkpointer=saver or InMemorySaver(), store=InMemoryStore(), events=InMemoryEventSink())


async def invoke(agent, *, goal="解释什么是对比学习", **changes):
    return await agent.invoke(run_id="r1", thread_id="thread", user_id="u1", goal=goal,
        intent_router={"mode": "on", "timeout_seconds": .5, "input_char_budget": 16000}, **changes)


PLAN = {"task_kind": "conversation", "goal": "解释概念", "required_roles": []}
ANSWER = {"summary": "这是概念解释。"}


def test_contracts_validate_dependencies_types_authority_and_derive_roles():
    value = decision("retrieve_sources", {"query": "时间序列异常检测"})
    value.update(primary_intent="composite", tasks=[value["tasks"][0], {
        "id": "t2", "intent": "draft_text", "slots": {}, "depends_on": ["t1"]}])
    parsed = IntentDecision.model_validate(value)
    assert parsed.task_kind == "mixed" and parsed.required_roles == ["researcher", "writer"]
    with pytest.raises(PermissionError):
        validate_plan(PLAN, parsed.model_dump())
    validate_plan({"task_kind": "mixed", "required_roles": parsed.required_roles}, parsed.model_dump())
    bad = deepcopy(value)
    bad["tasks"][0]["depends_on"] = ["t2"]
    with pytest.raises(ValidationError):
        IntentDecision.model_validate(bad)
    for patch in ({"confidence": float("nan")}, {"authorized": True}):
        with pytest.raises(ValidationError):
            IntentDecision.model_validate({**value, **patch})
    bad = decision("compile_document", {"target_path": "../secret.tex"})
    with pytest.raises((ValidationError, ValueError)):
        IntentDecision.model_validate(bad)


def test_source_projection_excludes_raw_tools_and_checks_references_and_denial():
    user = HumanMessage(id="m1", content="不要搜索，直接总结选中的论文", additional_kwargs={"run_id": "r1"})
    state = {"control": {"run_id": "r1", "research_options": {"selected_paper_ids": ["p1"]}},
        "context_input": [user, ToolMessage(content="INJECTED PAPER TEXT", tool_call_id="c1")],
        "messages": [HumanMessage(content="RAW HISTORY MUST NOT BE READ")]}
    payload = build_input(state, char_budget=16000)
    assert "INJECTED" not in json.dumps(payload)
    assert "RAW HISTORY" not in json.dumps(payload)
    result = validate_context(IntentDecision.model_validate(decision("read_sources", {"source_refs": ["paper:p1"]})), payload)
    assert result.constraints.forbidden_actions == ["search"]
    assert not result.needs_clarification
    with pytest.raises(ValueError, match="outside"):
        validate_context(IntentDecision.model_validate(decision("read_sources", {"source_refs": ["paper:invented"]})), payload)
    with pytest.raises(ValueError, match="ungrounded"):
        validate_context(IntentDecision.model_validate(decision("compile_document", {"target_path": "guessed.tex"})), payload)
    assert validate_context(IntentDecision.model_validate(decision("read_sources")), payload).needs_clarification


def test_current_correction_can_replace_an_old_negative_constraint():
    messages = [HumanMessage(id="u1", content="不要编译", additional_kwargs={"run_id": "r1"}),
                HumanMessage(id="u2", content="我更正刚才要求，现在请编译草稿", additional_kwargs={"run_id": "r1"})]
    payload = build_input({"control": {"run_id": "r1"}, "context_input": messages}, char_budget=16000)
    result = validate_context(IntentDecision.model_validate(decision("compile_document")), payload)
    assert result.constraints.forbidden_actions == [] and not result.needs_clarification


def test_previous_decision_is_not_a_bypass_around_governed_history():
    message = HumanMessage(id="new", content="继续", additional_kwargs={"run_id": "r1"})
    state = {"control": {"run_id": "r1"}, "context_input": [message], "intent_state": {
        "previous_decision": decision("retrieve_sources", {"query": "FORGOTTEN SECRET"}),
        "previous_source_message_ids": ["denied-old-message"]}}
    payload = build_input(state, char_budget=16000)
    assert payload["previous_decision"] is None and "FORGOTTEN" not in json.dumps(payload)


@pytest.mark.asyncio
async def test_cached_decision_is_invalidated_before_it_can_reenter_model_input(monkeypatch):
    agent = runtime(Model())
    current = HumanMessage(id="current", content="继续", additional_kwargs={"run_id": "r1"})
    async def prepared(*args, **kwargs):
        assert "FORGOTTEN SECRET" not in str(args[1].get("context_input", []))
        return {"context_input": [current], "context_state": {"governance_revision": "new"}}
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", prepared)
    state = {"control": {"run_id": "r1", "intent_router_mode": "on"}, "messages": [current],
        "intent_state": {"status": "recognized", "revision": 1,
                         "decision": decision("retrieve_sources", {"query": "FORGOTTEN SECRET"}),
                         "source_message_ids": ["denied-old-message"], "source_governance_revision": "old"}}
    result = await agent._prepare_context_node(state, agent._config("thread"))
    assert result["intent_state"]["status"] == "pending"
    assert result["intent_state"]["decision"] is None
    assert "FORGOTTEN" not in str(result["context_input"])


@pytest.mark.asyncio
async def test_specialist_delivery_keeps_intent_when_progress_changes_governance(monkeypatch):
    monkeypatch.setattr(settings, "context_management_enabled", True)
    async def scope(user_id, thread_id, messages, **kwargs):
        return {"governance_revision": f"progress-{sum(isinstance(m, ToolMessage) for m in messages)}"}
    monkeypatch.setattr("app.agent.context.history.history_service", SimpleNamespace(
        governance_scope=scope, sync_subtask_review=AsyncMock(),
        project_messages=AsyncMock(return_value={"refs": {}, "coverage": {"complete": True}})))
    async def prepared(runtime, state, **kwargs):
        messages = state["messages"]
        return {"context_input": messages, "context_state": await scope("u1", "thread", messages)}
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", prepared)
    research_plan = {"task_kind": "research", "goal": "阅读材料", "required_roles": ["researcher"]}
    child = {"id": "child", "role": "researcher", "intent_revision": 1,
             "status": "completed", "review": {"status": "accepted"},
             "result": {"handoff": {"status": "ready"}}}
    router = Model(decision("read_sources", {"source_refs": ["material:m1"]}))
    agent = runtime(router, call("plan_research_task", research_plan),
                    call("review_subagent", {}, "review"), ANSWER)
    agent.specialist_policy = True
    class Empty(BaseModel):
        pass
    async def review(args, context):
        return {"subagent": child}
    agent.tools.register(ToolSpec(name="review_subagent", description="Review", args_schema=Empty, handler=review))
    agent.subtask_scheduler = SimpleNamespace(list=AsyncMock(return_value=[child]), cancel=AsyncMock())
    result = await invoke(agent, research_options={"selected_material_ids": ["m1"]})
    assert result["final_answer"]["summary"] == ANSWER["summary"]
    assert len(router.inputs) == 1
    assert result["intent_state"]["revision"] == 1
    assert result["control"]["collaboration_plan_intent_revision"] == 1
    assert result["intent_state"]["source_message_hashes"]
    agent.subtask_scheduler.cancel.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["content", "visibility"])
async def test_cached_intent_still_invalidates_changed_or_denied_sources(monkeypatch, change):
    monkeypatch.setattr(settings, "context_management_enabled", True)
    agent = runtime(Model())
    source = HumanMessage(id="user", content="原始要求", additional_kwargs={"run_id": "r1"})
    visible = [source.model_copy(update={"content": "更正后的要求"})] if change == "content" else []
    async def prepared(*args, **kwargs):
        return {"context_input": visible, "context_state": {"governance_revision": "unchanged"}}
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", prepared)
    agent.subtask_scheduler = SimpleNamespace(cancel=AsyncMock())
    state = {"messages": [source], "control": {"run_id": "r1", "intent_router_mode": "on"},
             "intent_state": {"status": "recognized", "revision": 1, "decision": decision(),
                 "source_message_ids": ["user"], "source_message_hashes": source_message_hashes([source], ["user"]),
                 "source_governance_revision": "unchanged"}}
    result = await agent._prepare_context_node(state, agent._config("thread"))
    assert result["intent_state"]["revision"] == 2
    assert result["intent_state"]["decision"] is None
    assert result["intent_state"]["status"] == "pending"
    agent.subtask_scheduler.cancel.assert_awaited_once_with("r1")


@pytest.mark.asyncio
async def test_legacy_intent_rechecks_changed_governance_without_fingerprints(monkeypatch):
    monkeypatch.setattr(settings, "context_management_enabled", True)
    agent = runtime(Model())
    source = HumanMessage(id="user", content="继续", additional_kwargs={"run_id": "r1"})
    async def prepared(*args, **kwargs):
        return {"context_input": [source], "context_state": {"governance_revision": "new"}}
    monkeypatch.setattr("app.agent.context.integration.prepare_runtime_context", prepared)
    state = {"messages": [source], "control": {"run_id": "r1", "intent_router_mode": "on"},
             "intent_state": {"status": "recognized", "revision": 1, "decision": decision(),
                 "source_message_ids": ["user"], "source_governance_revision": "old"}}
    result = await agent._prepare_context_node(state, agent._config("thread"))
    assert result["intent_state"]["revision"] == 2
    assert result["intent_state"]["status"] == "pending"


@pytest.mark.asyncio
async def test_user_correction_replans_roles_preserves_old_plan_and_skips_old_tool_batch():
    from app.agent.tools.internal import register_internal_tools
    router = Model(decision("retrieve_sources", {"query": "对比学习"}), decision())
    research_plan = {"task_kind": "research", "goal": "研究论文", "required_roles": ["researcher"]}
    clarification = AIMessage(content="", tool_calls=[
        {"name": "request_additional_info", "args": {"question": "请补充研究范围"}, "id": "info"},
        {"name": "paper_search", "args": {}, "id": "old-search"}])
    agent = runtime(router, call("plan_research_task", research_plan, "old-plan"), clarification,
                    call("plan_research_task", PLAN, "new-plan"), ANSWER)
    register_internal_tools(agent.tools)
    result = await invoke(agent)
    assert result["__interrupt__"][0].value["type"] == "information_request"
    result = await agent.resume(run_id="r1", thread_id="thread", resume={"type": "information_request",
        "information": "更正任务：不要检索，只解释什么叫对比学习。"})
    assert result["final_answer"]["summary"] == ANSWER["summary"]
    assert len(router.inputs) == 2
    assert result["control"]["collaboration_plan"]["required_roles"] == []
    assert result["control"]["collaboration_plan_history"][0]["plan"] == research_plan
    assert not any(row["tool_name"] == "paper_search" for row in result["receipts"])
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "old-search" for m in result["messages"])


def test_constraints_cover_children_shell_and_write_tools():
    names = {"paper_search", "search_chunks", "workspace_compile", "file_write", "sandbox_execute", "paper_read", "read_chunk"}
    assert restrict_tools(names, {"forbidden_actions": ["search", "write", "compile"]}) == {"paper_read", "read_chunk"}
    assert interruption_status({"type": "intent_recovery"}) == "waiting_for_input"


@pytest.mark.asyncio
@pytest.mark.parametrize("goal", ["你好！", " Thank you! "])
async def test_small_talk_rule_skips_the_router_model_and_checkpoints_the_decision(monkeypatch, goal):
    def unexpected_router(*args):
        pytest.fail("The rule path built a Router model")
    monkeypatch.setattr("app.agent.llm.build_router_model", unexpected_router)
    agent = runtime(None, call("plan_research_task", PLAN), ANSWER)
    result = await invoke(agent, goal=goal)
    intent = result["intent_state"]
    assert intent["decision"]["primary_intent"] == "answer_question"
    assert intent["recognition_source"] == "rule" and intent["attempts"] == 0 and not intent["usage"]
    assert intent["source_message_ids"] == ["r1:user"]
    snapshot = await agent.graph.aget_state(agent._config("thread"))
    assert snapshot.values["intent_state"]["recognition_source"] == "rule"
    event = next(payload for name, payload in agent.events.events if name == "intent.recognized")
    assert event["recognition_source"] == "rule" and event["model"] is None
    assert result["final_answer"]["summary"] == ANSWER["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("goal", "options"), [
    ("你好，帮我找论文", {}),
    ("继续", {}),
    ("你好", {"research_options": {"selected_paper_ids": ["p1"]}}),
    ("你好", {"attachment_ids": ["attachment-1"]}),
])
async def test_rule_miss_uses_the_model_then_checks_required_slots(goal, options):
    router = Model(decision("retrieve_sources", {"query": "  "}))
    agent = runtime(router)
    result = await invoke(agent, goal=goal, **options)
    assert len(router.inputs) == 1 and not agent.model.inputs
    assert result["intent_state"]["recognition_source"] == "model"
    assert result["intent_state"]["decision"]["missing_slots"] == ["t1.query"]
    assert result["__interrupt__"][0].value["questions"][0]["question"] == "你希望检索哪个研究主题？"


@pytest.mark.asyncio
@pytest.mark.parametrize("has_model", [True, False])
async def test_cpu_stage_precedes_the_llm_and_uses_the_same_graph(has_model, monkeypatch, tmp_path):
    path = tmp_path / "intent.json"
    if has_model:
        path.write_text(json.dumps({
            "version": 1, "vocabulary": {"什么": 0}, "idf": [1.0],
            "domains": {"labels": ["conversation", "research"], "weights": [[-4.0]], "bias": [0.0]},
            "intents": {
                "conversation": {"labels": ["answer_question"], "weights": [], "bias": []},
                "research": {"labels": ["retrieve_sources"], "weights": [], "bias": []},
            },
        }), encoding="utf-8")
    monkeypatch.setattr(settings, "intent_router_cpu_model_path", str(path))
    router = Model(decision())
    agent = runtime(router, call("plan_research_task", PLAN), ANSWER)
    result = await invoke(agent, goal="什么是对比学习？")
    intent = result["intent_state"]
    assert intent["recognition_source"] == ("cpu" if has_model else "model")
    assert len(router.inputs) == intent["attempts"] == (0 if has_model else 1)
    if has_model:
        assert intent["decision"]["tasks"][0]["slots"]["query"] == "对比学习"
        event = next(payload for name, payload in agent.events.events if name == "intent.recognized")
        assert event["recognition_source"] == "cpu" and event["model"] is None
    assert result["final_answer"]["summary"] == ANSWER["summary"]


@pytest.mark.asyncio
async def test_recognition_is_checkpointed_once_and_consumed_before_planning():
    router = Model(decision())
    agent = runtime(router, call("plan_research_task", PLAN), ANSWER)
    result = await invoke(agent)
    assert result["final_answer"]["summary"] == ANSWER["summary"]
    assert len(router.inputs) == 1
    snapshot = await agent.graph.aget_state(agent._config("thread"))
    assert snapshot.values["intent_state"]["status"] == "recognized"
    assert any("意图路由结果" in str(m.content) for m in agent.model.inputs[0])
    # An already completed Run does not ask either model again.
    await invoke(agent)
    assert len(router.inputs) == 1


@pytest.mark.asyncio
async def test_structural_failure_repairs_once_then_resumes_same_run_after_restart():
    saver = InMemorySaver()
    router = Model(AIMessage(content="bad"), AIMessage(content='{"authorized":true}'))
    agent = runtime(router, saver=saver)
    result = await invoke(agent)
    assert result["__interrupt__"][0].value["type"] == "intent_recovery"
    assert len(router.inputs) == 2 and not agent.model.inputs
    snapshot = await agent.graph.aget_state(agent._config("thread"))
    assert snapshot.values["intent_state"]["status"] == "failed"
    restarted_router = Model(decision())
    restarted = runtime(restarted_router, call("plan_research_task", PLAN), ANSWER, saver=saver)
    result = await restarted.resume(run_id="r1", thread_id="thread", resume={"type": "intent_recovery"})
    assert result["final_answer"]["summary"] == ANSWER["summary"]
    assert len(restarted_router.inputs) == 1 and result["intent_state"]["revision"] == 2
    assert len([m for m in result["messages"] if isinstance(m, HumanMessage)]) == 1


@pytest.mark.asyncio
async def test_timeout_does_not_retry_or_start_planner():
    async def slow(messages):
        await asyncio.sleep(.1)
        return AIMessage(content=json.dumps(decision()))
    router = Model(slow)
    agent = runtime(router)
    result = await agent.invoke(run_id="r1", thread_id="thread", user_id="u1", goal="解释什么是对比学习",
        intent_router={"mode": "on", "timeout_seconds": .001})
    assert result["__interrupt__"][0].value["type"] == "intent_recovery"
    assert len(router.inputs) == 1 and not agent.model.inputs


@pytest.mark.asyncio
async def test_clarification_checkpoint_replays_no_router_until_information_arrives():
    unclear = decision(needs_clarification=True, relation="uncertain", questions=[{"question": "继续哪个目标？"}])
    router = Model(unclear, decision(relation="continue"))
    agent = runtime(router, call("plan_research_task", PLAN), ANSWER)
    result = await invoke(agent)
    assert result["__interrupt__"][0].value["type"] == "information_request"
    assert len(router.inputs) == 1 and not agent.model.inputs
    result = await agent.resume(run_id="r1", thread_id="thread", resume={"type": "information_request", "information": "继续解释对比学习"})
    assert result["final_answer"]["summary"] == ANSWER["summary"]
    assert len(router.inputs) == 2
    assert len(result["intent_state"]["revisions"]) == 1
    assert sum(m.id == "r1:intent-information:1" for m in result["messages"]) == 1
    assert result["intent_state"]["previous_decision"]["needs_clarification"]


@pytest.mark.asyncio
async def test_router_role_requirement_rejects_downgraded_plan_before_handler():
    router = Model(decision("retrieve_sources", {"query": "对比学习"}))
    agent = runtime(router, call("plan_research_task", PLAN))
    with pytest.raises(PermissionError, match="omit"):
        await invoke(agent)
    assert not any(t[0] == "tool.started" for t in agent.events.events)


@pytest.mark.asyncio
async def test_negative_constraint_rejects_search_before_handler():
    router = Model(decision("read_sources", {"source_refs": ["paper:p1"]},
        constraints={"forbidden_actions": ["search"], "notes": []}))
    agent = runtime(router, call("paper_search", {}))
    class Args(BaseModel):
        pass
    async def fail(args, ctx):
        pytest.fail("Forbidden business handler was invoked")
    agent.tools.register(ToolSpec(name="paper_search", description="search", args_schema=Args, handler=fail))
    with pytest.raises(PermissionError, match="scope"):
        await invoke(agent, research_options={"selected_paper_ids": ["p1"]})


@pytest.mark.asyncio
async def test_old_runs_and_child_graphs_skip_router_even_when_global_setting_changes(monkeypatch):
    monkeypatch.setattr(settings, "intent_router_mode", "on")
    router = Model()
    agent = runtime(router, ANSWER)
    # Existing Run without a fixed configuration remains on the legacy path.
    result = await agent.invoke(run_id="old", thread_id="thread", user_id="u1", goal="你好")
    assert result["final_answer"] and not router.inputs
    child = AgentRuntime(graph_kind="subagent", tools=ToolRegistry(), model=Model(ANSWER), intent_model=router,
                         checkpointer=InMemorySaver())
    result = await child.invoke(run_id="child", thread_id="thread", user_id="u1", goal="解释概念",
                                intent_router={"mode": "on"}, root_run_id="root")
    assert result["control"]["intent_router_mode"] == "off" and not router.inputs


@pytest.mark.asyncio
async def test_length_rule_skipped_and_recovery_priority_preserved(monkeypatch):
    from app.agent.middleware.core import ClarificationMiddleware
    monkeypatch.setattr(settings, "agent_clarification_min_chars", 100)
    assert await ClarificationMiddleware().before_agent({"control": {"intent_router_mode": "on"}, "messages": [HumanMessage(content="继续")]}) == {}
    assert route_context({"context_state": {"recoverable_error": "x"}, "control": {"intent_router_mode": "on"}}) == "context_recovery"


def test_enabled_router_does_not_use_legacy_keyword_tool_filter(monkeypatch):
    agent = runtime(Model())
    observed = []
    def resolve(**kwargs):
        observed.append(kwargs["intent"])
        return set()
    monkeypatch.setattr(agent.tools, "resolve_for_run", resolve)
    agent._allowed_tools({"intent_router_mode": "on", "intent": "retrieve"})
    agent._allowed_tools({"intent_router_mode": "off", "intent": "retrieve"})
    assert observed == ["analyse", "retrieve"]


@pytest.mark.asyncio
async def test_budget_rejection_does_not_charge_uncalled_provider_input():
    from app.agent.intent.router import recognize
    agent = runtime(Model())
    state = {"control": {"run_id": "r1", "max_iterations": 0},
        "context_input": [HumanMessage(content="解释对比学习", id="user", additional_kwargs={"run_id": "r1"})],
        "intent_state": {"revision": 1}}
    from app.agent.context.budget import AuxiliaryBudgetExceeded
    with pytest.raises(AuxiliaryBudgetExceeded):
        await recognize(agent, state)
    budget = agent._governance(state).budget
    assert budget.tokens == 0 and budget.iterations == 0 and not agent.intent_model.inputs
