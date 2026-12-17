"""Workspace/Router range compatibility and bounded, private repair diagnostics."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from app.agent.events import InMemoryEventSink
from app.agent.governance import Governance
from app.agent.intent.contracts import IntentDecision, TargetRange, WritingSlots
from app.agent.intent.router import build_input, publish, recognize, validation_diagnostics


def decision(bounds):
    return {"primary_intent": "revise_text", "confidence": .95, "tasks": [
        {"id": "t1", "intent": "revise_text", "slots": {
            "target_path": "main.tex", "target_range": bounds}, "depends_on": []}],
        "constraints": {"forbidden_actions": ["search", "compile"]}}


def setup(*responses):
    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=[
        AIMessage(content=json.dumps(value)) for value in responses]))
    governance = Governance()
    runtime = SimpleNamespace(intent_model=model, _governance=lambda _: governance,
        _budget_snapshot=lambda _: {}, events=InMemoryEventSink())
    state = {"context_input": [HumanMessage(id="m1", content="修改main.tex第1至4行，保存候选，不要检索，不要编译。",
                 additional_kwargs={"run_id": "range-test"})],
        "control": {"run_id": "range-test", "task_type": "writing", "project_id": "project",
                    "target_path": "main.tex", "target_range": {"start_line": 1, "end_line": 4}},
        "intent_state": {}, "evidence": []}
    return runtime, state


def test_range_schema_exposes_workspace_keys_and_positive_integer_constraints():
    schema = TargetRange.model_json_schema()
    assert set(schema["properties"]) == {"start_line", "end_line"}
    assert schema["additionalProperties"] is False
    assert all(field["minimum"] == 1 for field in schema["properties"].values())
    assert "$ref" in WritingSlots.model_json_schema()["properties"]["target_range"]["anyOf"][0]


@pytest.mark.parametrize("bounds", [{"start_line": 1, "end_line": 4}, {"start": 1, "end": 4}])
def test_current_and_legacy_checkpoint_ranges_emit_only_workspace_keys(bounds):
    parsed = IntentDecision.model_validate(decision(bounds))
    assert parsed.tasks[0].slots["target_range"] == {"start_line": 1, "end_line": 4}
    assert IntentDecision.model_validate(parsed.model_dump()) == parsed


@pytest.mark.parametrize("bounds", [
    {"start_line": 0, "end_line": 4}, {"start_line": 5, "end_line": 4},
    {"start_line": True, "end_line": 4}, {"start_line": "1", "end_line": 4},
    {"start_line": 1.0, "end_line": 4}, {"start_line": 1},
    {"start_line": 1, "end_line": 4, "end": 99},
    {"start": 1, "end_line": 4}, {"start": 0, "end": 4},
    {"start": 5, "end": 4}, {"start": True, "end": 4},
])
def test_invalid_or_ambiguous_ranges_remain_rejected(bounds):
    with pytest.raises(ValidationError):
        IntentDecision.model_validate(decision(bounds))


@pytest.mark.asyncio
async def test_router_can_copy_real_workspace_scope_without_false_recovery():
    bounds = {"start_line": 1, "end_line": 4}
    runtime, state = setup(decision(bounds))
    payload = build_input(state, char_budget=16000)
    assert payload["workspace_scope"]["target_range"] == bounds
    result = (await recognize(runtime, state))["intent_state"]
    assert result["status"] == "recognized"
    assert result["attempts"] == 1 and result["validation_failures"] == []
    assert result["decision"]["tasks"][0]["slots"]["target_range"] == bounds
    assert result["required_roles"] == ["writer"]
    assert not result["decision"]["needs_clarification"]
    assert set(result["decision"]["constraints"]["forbidden_actions"]) == {"search", "compile"}
    runtime.intent_model.ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_range_order_error_is_specific_and_second_attempt_can_correct_it():
    runtime, state = setup(decision({"start_line": 5, "end_line": 4}),
                           decision({"start_line": 1, "end_line": 4}))
    result = (await recognize(runtime, state))["intent_state"]
    assert result["status"] == "recognized" and result["attempts"] == 2
    failures = result["validation_failures"]
    assert failures == [{"attempt": 1, "errors": [{
        "location": ["tasks", 0, "target_range"], "code": "value_error", "reason": "range_order"}]}]
    retry = runtime.intent_model.ainvoke.await_args_list[1].args[0][-1].content
    assert "range_order" in retry and "start_line/end_line" in retry
    assert result["error"] is None


@pytest.mark.asyncio
async def test_two_failed_attempts_publish_only_sanitized_field_diagnostics():
    secret = "PRIVATE_MODEL_VALUE_OR_UNKNOWN_KEY"
    raw = decision({"start_line": secret, "end_line": 4, secret: secret})
    runtime, state = setup(raw, raw)
    result = (await recognize(runtime, state))["intent_state"]
    assert result["status"] == "failed" and result["attempts"] == 2
    assert runtime.intent_model.ainvoke.await_count == 2
    assert len(result["validation_failures"]) == 2
    await publish(runtime, {**state, "intent_state": result})
    assert runtime.events.events[0][0] == "intent.failed"
    public = runtime.events.events[0][1]
    assert public["validation_failures"] == result["validation_failures"]
    retry = runtime.intent_model.ainvoke.await_args_list[1].args[0][-1].content
    for value in (result, public, retry):
        assert secret not in json.dumps(value)
    assert "<unknown>" in json.dumps(result["validation_failures"])
    assert "int_type" in json.dumps(result["validation_failures"])


def test_non_schema_errors_do_not_echo_context_or_provider_values():
    assert validation_diagnostics(ValueError("PRIVATE_SOURCE_IDENTIFIER")) == [
        {"location": [], "code": "context_validation_failed"}]


def test_dependency_and_path_validation_are_not_relaxed_by_range_compatibility():
    raw = decision({"start": 1, "end": 4})
    raw["tasks"][0]["depends_on"] = ["unknown-task"]
    with pytest.raises(ValidationError):
        IntentDecision.model_validate(raw)
    raw = decision({"start": 1, "end": 4})
    raw["tasks"][0]["slots"]["target_path"] = "../private.tex"
    with pytest.raises(ValidationError):
        IntentDecision.model_validate(raw)
