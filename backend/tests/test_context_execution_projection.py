"""Current-turn compaction must preserve execution identity and raw history."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent.context.budget import ContextPolicy, TokenMeter
from app.agent.context.engine import ContextEngine, ContextRecoveryRequired
from app.agent.context.execution_projection import closed_tool_groups, project_execution_groups


def fixture(count=4):
    messages = [HumanMessage(id="user", content="只读，显存8GB，随机种子42")]
    for index in range(count):
        messages.extend([
            AIMessage(id=f"a{index}", content="", tool_calls=[{"id": f"c{index}",
                "name": "delegate_subagent", "args": {"context": "x" * 5000}}]),
            ToolMessage(id=f"t{index}", tool_call_id=f"c{index}", content=json.dumps({
                "status": "ok", "output": {"subtasks": [{"id": f"child{index}", "status": "completed",
                    "review": {"status": "accepted"}, "result": {"handoff": {"status": "ready"}}}]}}))])
    refs = {str(message.id): "history:" + str(message.id) for message in messages}
    return messages, {"ready_message_ids": list(refs), "source_refs": refs}


@pytest.mark.asyncio
async def test_current_turn_arguments_compact_without_touching_original_history():
    messages, scope = fixture()
    before = [message.model_dump() for message in messages]
    view, state = await ContextEngine().prepare(messages, scope=scope, policy=ContextPolicy(work_budget=6500))
    assert state["execution_groups"]
    assert state["budget"]["input_tokens"] < 6500
    assert view[0] == messages[0]
    assert [message.model_dump() for message in messages] == before
    records = [json.loads(message.content) for message in view if message.id.startswith("context-execution:")]
    assert records and records[0]["operations"][0]["subtasks"][0]["review"] == "accepted"
    assert records[0]["call_arguments_ref"] == "history:a0"


def test_pending_parallel_group_and_missing_durable_source_remain_verbatim():
    messages, scope = fixture(1)
    messages[1].tool_calls.append({"id": "pending", "name": "paper_read", "args": {"paper_id": "p"}, "type": "tool_call"})
    assert closed_tool_groups(messages, scope) == []
    messages, scope = fixture(1)
    scope["ready_message_ids"].remove("a0")
    assert closed_tool_groups(messages, scope) == []


def test_unknown_execution_is_not_promoted_to_success_and_refs_revalidate():
    messages, scope = fixture(1)
    messages[-1].content = json.dumps({"status": "error", "error_detail": {
        "code": "unknown_result", "outcome": "unknown", "next_action": "reconcile"}})
    group = closed_tool_groups(messages, scope)[0]
    record = json.loads(project_execution_groups(messages, [group], {"a0"})[-1].content)
    assert record["operations"][0]["outcome"] == "unknown"
    assert record["operations"][0]["next_action"] == "reconcile"
    scope["blocked_message_ids"] = ["t0"]
    assert closed_tool_groups(messages, scope) == []


def test_flat_bounded_subtask_observation_preserves_missing_input_after_projection():
    messages, scope = fixture(1)
    messages[-1].content = json.dumps({"status": "ok", "output": {"subtasks": [{
        "id": "child", "status": "completed", "review": {"status": "blocked"},
        "handoff_status": "needs_input", "gaps": ["Missing source"]}]}})
    group = closed_tool_groups(messages, scope)[0]
    child = json.loads(group["record"].content)["operations"][0]["subtasks"][0]
    assert child["handoff_status"] == "needs_input"
    assert child["has_input_gaps"] and child["review"] == "blocked"


@pytest.mark.asyncio
async def test_missing_refs_disable_previously_committed_projection():
    messages, scope = fixture()
    _, state = await ContextEngine().prepare(messages, scope=scope, policy=ContextPolicy(work_budget=6500))
    with pytest.raises(ContextRecoveryRequired) as stopped:
        await ContextEngine().prepare(messages, context_state=state, scope={}, policy=ContextPolicy(work_budget=6500))
    assert not stopped.value.state["execution_groups"]
    assert stopped.value.state["recoverable_error"]["reason"] == "current_turn_irreducible_after_projection"


def test_breakdown_sums_to_conservative_total_including_call_arguments_and_schemas():
    messages, _ = fixture(1)
    messages.insert(0, SystemMessage(id="runtime-instructions", content="fixed"))
    counted = TokenMeter().count(messages, [{"type": "function", "function": {"name": "paper_read"}}])
    assert sum(counted["breakdown"].values()) == counted["input_tokens"]
    assert counted["breakdown"]["call_arguments"] > 5000
    assert counted["breakdown"]["fixed_prompt"] > 0
    assert counted["breakdown"]["tool_schemas"] > 0


@pytest.mark.asyncio
async def test_fixed_overflow_gives_actionable_reason_and_window_safety_reserve():
    with pytest.raises(ContextRecoveryRequired) as stopped:
        await ContextEngine().prepare([SystemMessage(id="runtime-instructions", content="x" * 7000),
            HumanMessage(id="u", content="hi")], policy=ContextPolicy(work_budget=6000))
    assert stopped.value.state["recoverable_error"]["reason"] == "fixed_instructions_or_tools_exceed_budget"
    assert ContextPolicy(work_budget=10000, model_window=8000, output_reserve=1000, safety_margin=2000).effective_budget == 5000
