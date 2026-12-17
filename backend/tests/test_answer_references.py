"""Exact citation identity and bounded, tool-free answer format repair."""
import json
import pytest
from langchain_core.messages import AIMessage
from app.agent.runtime.references import normalize_references, ReferenceValidationError
from test_phase22_runtime import runtime_for, invoke, lookup_call


@pytest.mark.parametrize("reference", ["p06", "unknown:p06", "chunk:invented"])
@pytest.mark.parametrize("available", [["regional:p06"], ["regional:p06", "survey:p06"]])
def test_never_guess_page_suffix(reference, available):
    with pytest.raises(ReferenceValidationError):
        normalize_references({"summary": f"事实 [{reference}]"}, available)


@pytest.mark.parametrize("summary", ["结果 (p06)", "结果见 p06", "结果 (unknown:p06)"])
def test_changing_reference_punctuation_cannot_bypass_validation(summary):
    with pytest.raises(ReferenceValidationError):
        normalize_references({"summary": summary}, ["regional:p06"])


def test_inline_and_claim_refs_attach_citations_without_changing_input():
    original = {"summary": "结果 [regional:p06]，使用 [CLS] 和 `example [p06]`。",
                "claims": [{"text": "事实", "evidence_id": "survey:p03"}]}
    result = normalize_references(original, ["regional:p06", "survey:p03"])
    assert {c["evidence_id"] for c in result["citations"]} == {"regional:p06", "survey:p03"}
    assert "citations" not in original


def test_execution_alias_allowed_but_not_for_experiment():
    assert normalize_references({"summary": "产物 [artifact]"}, ["workspace-compile:1"],
        aliases={"artifact": "workspace-compile:1"})["summary"] == "产物 [workspace-compile:1]"
    with pytest.raises(ReferenceValidationError):
        normalize_references({"experiments": [{"evidence_ids": ["workspace-compile:1"]}]},
            ["workspace-compile:1"], research_evidence_ids=[])


def output(summary):
    return AIMessage(content=json.dumps({"summary": summary, "claims": [], "citations": []}),
        usage_metadata={"input_tokens": 10, "output_tokens": 10, "total_tokens": 20})


@pytest.mark.asyncio
async def test_repairs_inline_reference_and_persists_validated_source_once():
    runtime, sink = runtime_for([lookup_call(), output("结果 [p06]"), output("结果 [ev-1]")])
    result = await invoke(runtime)
    assert result["final_answer"]["citations"][0]["snippet"] == "A measured retrieval result."
    assert result["control"]["answer_format_corrections"] == 1
    assert result["budget_state"]["tokens"] == 40
    assert len(result["receipts"]) == 1
    assert sum(kind == "answer.correction_requested" for kind, _ in sink.events) == 1
    before = len(runtime.model.messages)
    assert (await invoke(runtime))["final_answer"] == result["final_answer"]
    assert len(runtime.model.messages) == before
    runtime.model.responses.append(output("第二轮"))
    await runtime.invoke(run_id="next", thread_id="research-thread", user_id="user", goal="继续",
        research_options={})
    assert not any(str(m.id).endswith(":answer-format") for m in runtime.model.messages[-1])


@pytest.mark.asyncio
async def test_three_bad_generations_exhaust_two_corrections_and_charge_all():
    runtime, sink = runtime_for([output("[p06]") for _ in range(3)])
    with pytest.raises(ValueError, match="correction limit"):
        await invoke(runtime)
    assert sum(kind == "answer.correction_requested" for kind, _ in sink.events) == 2
    assert sum(kind == "context.usage" for kind, _ in sink.events) == 3
    assert not any(kind == "run.completed" for kind, _ in sink.events)
    saved = await runtime.graph.aget_state(runtime._config("research-thread"))
    assert saved.values["control"]["answer_format_corrections"] == 2


@pytest.mark.asyncio
async def test_format_repair_rejects_new_tool_calls():
    runtime, sink = runtime_for([output("[p06]"), lookup_call()])
    with pytest.raises(ValueError, match="cannot call tools"):
        await invoke(runtime)
    state = await runtime.graph.aget_state(runtime._config("research-thread"))
    assert not state.values.get("receipts")
    assert not any(kind == "run.completed" for kind, _ in sink.events)


@pytest.mark.asyncio
async def test_resume_keeps_repair_counter_and_does_not_replay_lookup():
    runtime, _ = runtime_for([lookup_call(), output("[p06]")])
    # Simulates transport failure after the format-correction checkpoint.
    with pytest.raises(IndexError):
        await invoke(runtime)
    from app.agent.runtime.core import AgentRuntime
    from test_phase22_runtime import ScriptedModel
    recovered = AgentRuntime(model=ScriptedModel([output("[ev-1]")]), tools=runtime.tools,
        checkpointer=runtime.checkpointer)
    result = await invoke(recovered)
    assert result["control"]["answer_format_corrections"] == 1
    assert len(result["receipts"]) == 1 and result["budget_state"]["tokens"] == 40
