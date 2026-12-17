import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from langchain_core.messages import AIMessage, HumanMessage
from app.agent.intent.contracts import IntentDecision, parse_model_decision
from app.agent.intent.router import recognize
from app.agent.governance import Governance


def captured():
    return json.loads(Path(__file__).with_name("fixtures").joinpath("intent_primary_mismatch.json").read_text(encoding="utf-8"))


def test_captured_response_repairs_only_primary_and_keeps_strict_schema():
    raw = captured()
    with pytest.raises(ValidationError, match="primary_intent must agree"):
        IntentDecision.model_validate(raw)
    decision, repairs = parse_model_decision(json.dumps(raw))
    expected = deepcopy(raw)
    expected["primary_intent"] = "composite"
    assert decision == IntentDecision.model_validate(expected)
    assert raw["primary_intent"] == "design_experiment"
    assert repairs == [{"field": "primary_intent", "original": "design_experiment", "normalized": "composite", "reason": "derived_from_validated_tasks"}]


def test_single_task_composite_is_derived():
    raw = captured()
    raw["tasks"] = [raw["tasks"][0]]
    raw["primary_intent"] = "composite"
    decision, _ = parse_model_decision(json.dumps(raw))
    assert decision.primary_intent == "read_sources"


@pytest.mark.parametrize("change", ["unknown_primary", "contradiction", "unsupported_primary", "unsupported_task", "bad_task", "bad_slots", "bad_dependency", "duplicate_id", "missing_primary", "bad_confidence"])
def test_other_invalid_outputs_remain_rejected(change):
    raw = captured()
    if change == "unknown_primary": raw["primary_intent"] = "invented"
    elif change == "contradiction": raw["primary_intent"] = "compile_document"
    elif change == "unsupported_primary": raw["primary_intent"] = "unsupported"
    elif change == "unsupported_task": raw["tasks"][0]["intent"] = "unsupported"; raw["tasks"][0]["slots"] = {}
    elif change == "bad_task": raw["tasks"][0]["intent"] = "invented"
    elif change == "bad_slots": raw["tasks"][0]["slots"]["invented"] = True
    elif change == "bad_dependency": raw["tasks"][0]["depends_on"] = ["t2"]
    elif change == "duplicate_id": raw["tasks"][1]["id"] = "t1"
    elif change == "missing_primary": raw.pop("primary_intent")
    elif change == "bad_confidence": raw["confidence"] = 2
    with pytest.raises(ValidationError): parse_model_decision(json.dumps(raw))


@pytest.mark.asyncio
async def test_router_repairs_without_another_model_call_and_records_change():
    raw = captured()
    material = raw["tasks"][0]["slots"]["source_refs"][0].removeprefix("material:")
    message = raw["tasks"][1]["slots"]["source_refs"][1].removeprefix("message:")
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content=json.dumps(raw))))
    governance = Governance()
    runtime = SimpleNamespace(intent_model=model, _governance=lambda _:governance, _budget_snapshot=lambda _: {})
    state = {"context_input": [HumanMessage(id=message, content="依据所选材料设计消融方案。", additional_kwargs={"run_id":"test"})], "control":{"run_id":"test", "research_options":{"selected_material_ids":[material]}}, "intent_state":{}, "evidence":[]}
    result = (await recognize(runtime,state))["intent_state"]
    assert result["status"] == "recognized"
    assert result["normalizations"][0]["original"] == "design_experiment"
    assert result["decision"]["primary_intent"] == "composite"
    assert result["decision"]["tasks"][1]["depends_on"] == ["t1"]
    model.ainvoke.assert_awaited_once()
