"""Source identity and clarification regression; no live services or model calls."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from app.agent.intent.contracts import IntentDecision
from app.agent.intent.router import build_input, validate_context


def decision(intent="read_sources", slots=None, **patch):
    return IntentDecision.model_validate({
        "primary_intent": intent, "confidence": .95,
        "tasks": [{"id": "t1", "intent": intent, "slots": slots or {}, "depends_on": []}],
        **patch,
    })


def payload(text="总结选中的论文", **options):
    return build_input({"control": {"run_id": "r", "research_options": options},
        "context_input": [HumanMessage(id="current", content=text,
                                      additional_kwargs={"run_id": "r"})]}, char_budget=16000)


def test_projection_exposes_only_canonical_ids():
    value = payload(selected_paper_ids=["same"], selected_material_ids=["same"])
    assert set(value["available_source_refs"]) == {
        "paper:same", "material:same", "message:current"}


def test_unique_legacy_alias_is_normalized_and_deduplicated():
    result = validate_context(decision(slots={"source_refs": ["p", "paper:p"]}),
                              payload(selected_paper_ids=["p"]))
    assert result.tasks[0].slots["source_refs"] == ["paper:p"]


def test_ambiguous_alias_does_not_choose_a_source_domain():
    with pytest.raises(ValueError, match="ambiguous"):
        validate_context(decision(slots={"source_refs": ["same"]}),
                         payload(selected_paper_ids=["same"], selected_material_ids=["same"]))


def test_explicit_but_unavailable_domain_is_not_reinterpreted_as_a_legacy_alias():
    with pytest.raises(ValueError, match="outside"):
        validate_context(decision(slots={"source_refs": ["paper:gone"]}),
                         payload(selected_material_ids=["paper:gone"]))


@pytest.mark.parametrize("ref", ["paper:revoked", "material:revoked", "message:revoked", "revoked"])
def test_inaccessible_source_is_never_repaired_by_guessing(ref):
    with pytest.raises(ValueError, match="outside"):
        validate_context(decision(slots={"source_refs": [ref]}), payload())


def test_prior_legacy_decision_is_canonicalized_without_mutating_checkpoint():
    previous = decision(slots={"source_refs": ["p"]}).model_dump()
    state = {"control": {"run_id": "r", "research_options": {"selected_paper_ids": ["p"]}},
        "context_input": [HumanMessage(id="earlier", content="总结该论文"),
                          HumanMessage(id="current", content="继续", additional_kwargs={"run_id": "r"})],
        "intent_state": {"previous_decision": previous, "previous_source_message_ids": ["earlier"]}}
    before = deepcopy(previous)
    value = build_input(state, char_budget=16000)
    assert value["previous_decision"]["tasks"][0]["slots"]["source_refs"] == ["paper:p"]
    assert previous == before


def test_prior_decision_with_revoked_selected_source_is_not_projected():
    state = {"control": {"run_id": "r"},
        "context_input": [HumanMessage(id="earlier", content="阅读论文"),
                          HumanMessage(id="current", content="继续", additional_kwargs={"run_id": "r"})],
        "intent_state": {"previous_decision": decision(slots={"source_refs": ["paper:revoked"]}).model_dump(),
                         "previous_source_message_ids": ["earlier"]}}
    assert build_input(state, char_budget=16000)["previous_decision"] is None


def test_optional_style_does_not_block_a_fully_specified_chat_candidate():
    result = validate_context(decision("draft_text", {"query": "写一句研究动机"},
        needs_clarification=True, missing_slots=["t1.output_requirements.style"],
        questions=[{"question": "你希望使用什么写作风格？"}]), payload("在聊天中写一句研究动机"))
    assert not result.needs_clarification
    assert result.missing_slots == [] and result.questions == []


def test_actual_missing_topic_question_is_retained():
    result = validate_context(decision("draft_text", needs_clarification=True,
        missing_slots=["research_topic"], questions=[{"question": "你的课题是什么？"}]),
        payload("写出该论文与我的课题的关联"))
    assert result.needs_clarification and result.questions


def test_missing_source_and_execution_range_remain_blocking():
    assert validate_context(decision(), payload()).needs_clarification
    result = validate_context(decision("revise_text", {"target_path": "chapter.tex"}),
                              payload("润色 chapter.tex"))
    assert result.needs_clarification and "t1.target_range" in result.missing_slots


def test_canonicalization_does_not_remove_explicit_prohibitions():
    result = validate_context(decision(slots={"source_refs": ["p"]}),
        payload("不要搜索，也不要修改文件，阅读选中论文", selected_paper_ids=["p"]))
    assert result.tasks[0].slots["source_refs"] == ["paper:p"]
    assert result.constraints.forbidden_actions == ["search", "write"]


def test_retrieval_dependency_supplies_future_source_without_asking_now():
    value = IntentDecision.model_validate({"primary_intent": "composite", "confidence": .9,
        "tasks": [{"id": "find", "intent": "retrieve_sources", "slots": {"query": "检索增强"}},
                  {"id": "read", "intent": "read_sources", "depends_on": ["find"]}]})
    assert not validate_context(value, payload("先找论文，再总结检索结果")).needs_clarification


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_router_budget_stop_is_not_converted_into_recognition_recovery(monkeypatch, wrapped):
    from app.agent.context.budget import AuxiliaryBudgetExceeded
    from app.agent.context.integration import BudgetedContextModel
    from app.agent.governance import Governance, RunBudget
    from app.agent.intent.router import recognize
    from app.reliability.errors import BudgetExceeded

    exhausted = BudgetExceeded("tokens", limit=20_000, used=20_001)
    failure = AuxiliaryBudgetExceeded(str(exhausted)) if wrapped else exhausted
    failure.detail = exhausted.detail
    async def stop(*args):
        raise failure
    monkeypatch.setattr(BudgetedContextModel, "ainvoke", stop)
    governance = Governance(budget=RunBudget())
    runtime = SimpleNamespace(intent_model=object(), _governance=lambda state: governance,
                              _budget_snapshot=lambda value: {})
    state = {"control": {"run_id": "r"}, "context_input": [HumanMessage(
        id="current", content="解释正则化", additional_kwargs={"run_id": "r"})]}
    with pytest.raises(type(failure)) as caught:
        await recognize(runtime, state)
    assert caught.value.detail.budget == {"dimension": "tokens", "limit": 20_000, "used": 20_001}


@pytest.mark.asyncio
async def test_non_budget_recognition_failure_still_uses_existing_recovery(monkeypatch):
    from app.agent.context.integration import BudgetedContextModel
    from app.agent.governance import Governance, RunBudget
    from app.agent.intent.router import recognize

    async def stop(*args):
        raise RuntimeError("provider failed")
    monkeypatch.setattr(BudgetedContextModel, "ainvoke", stop)
    governance = Governance(budget=RunBudget())
    runtime = SimpleNamespace(intent_model=object(), _governance=lambda state: governance,
                              _budget_snapshot=lambda value: {})
    state = {"control": {"run_id": "r"}, "context_input": [HumanMessage(
        id="current", content="解释正则化", additional_kwargs={"run_id": "r"})]}
    result = await recognize(runtime, state)
    assert result["intent_state"]["status"] == "failed"
    assert result["intent_state"]["error"] == "RuntimeError"


@pytest.mark.parametrize("text,action", [("不准检索论文", "search"), ("不允许编译", "compile")])
def test_explicit_prohibitions_are_retained_without_model_permission(text, action):
    from app.agent.intent.contracts import explicit_restrictions, restrict_tools
    forbidden = explicit_restrictions(text)
    assert action in forbidden
    tools = {"paper_search", "workspace_compile", "sandbox_execute"}
    result = restrict_tools(tools, {"forbidden_actions": list(forbidden)})
    assert "sandbox_execute" not in result
    assert ("paper_search" if action == "search" else "workspace_compile") not in result
