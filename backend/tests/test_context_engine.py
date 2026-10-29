"""Offline source-labelled safety regressions; no network, DB, or live models."""
import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent.context.budget import ContextPolicy, TokenMeter, stable_json
from app.agent.context.branches import lexical_similarity, project_branches, split_turns
from app.agent.context.engine import ContextEngine, ContextRecoveryRequired
from app.agent.context.usage import record_usage, usage_record


CASES = json.loads((Path(__file__).parent / "fixtures/context_cases.json").read_text(encoding="utf-8"))


def conversation(count=8, body=2000):
    rows = [SystemMessage(id="system", content="Stable system instruction")]
    for i in range(count):
        rows.extend([HumanMessage(id=f"u{i}", content=f"Task step {i}"),
                     AIMessage(id=f"a{i}", content="result " + "x" * body)])
    rows.append(HumanMessage(id="current", content="Continue the task"))
    return rows


class SummaryModel:
    def __init__(self, *, fail_at=None, invalid=None):
        self.calls = 0
        self.fail_at = fail_at
        self.invalid = invalid

    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == self.fail_at:
            raise RuntimeError("controlled provider failure")
        source = json.loads(messages[-1].content)
        ids = list(source["source_message_ids"])
        if self.invalid == "unknown":
            ids.append("not-a-source")
        if self.invalid == "missing":
            ids.pop()
        result = {"goal": "Complete research task", "constraints": [], "corrections": [],
            "conclusions": ["Earlier steps completed"], "completed": ["Steps reviewed"], "todos": [],
            "evidence_refs": [item["ref"] for item in source["sources"]], "source_message_ids": ids}
        if self.invalid == "refs":
            result["evidence_refs"].append("forged-ref")
        if self.invalid == "schema":
            result.pop("constraints")
        if self.invalid == "huge":
            result["conclusions"] = ["y" * 100_000]
        return AIMessage(content=json.dumps(result), usage_metadata={"input_tokens": 100,
            "output_tokens": 20, "total_tokens": 120})


async def main_classifier(_):
    return {"label": "main_task", "confidence": 1}


def engine(model=None, budget=20_000, **kwargs):
    return ContextEngine(model=model, token_counter=len, classifier=main_classifier,
        policy=ContextPolicy(work_budget=budget, output_reserve=0), **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [case for case in CASES if case["category"] == "budget"], ids=lambda c: c["id"])
async def test_labelled_budget_boundaries(case):
    policy = ContextPolicy(**case["policy"])
    rows = [SystemMessage(id="sys", content="f"), HumanMessage(id=case["source"], content="x" * case["size"])]
    runner = ContextEngine(token_counter=len, policy=policy)
    if case["expected"] == "pause":
        with pytest.raises(ContextRecoveryRequired) as captured:
            await runner.prepare(rows, case.get("tools", []), manual=case.get("manual", False))
        assert captured.value.state["recoverable_error"]["type"] == "context_recovery"
        assert captured.value.state["covered_message_ids"] == []
        assert rows[-1].content == "x" * case["size"]
    else:
        projection, state = await runner.prepare(rows, case.get("tools", []), manual=case.get("manual", False))
        assert state["budget"]["input_tokens"] < policy.effective_budget
        assert state["last_result"]["reason"] == case["expected"]
        assert [message.id for message in projection] == ["sys", case["source"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [case for case in CASES if case["category"] == "protected"], ids=lambda c: c["id"])
async def test_labelled_constraints_never_pruned(case):
    rows = [HumanMessage(id="anchor", content="Research memory retrieval"), AIMessage(id="anchor-a", content="Working"),
        HumanMessage(id=case["source"], content=case["text"]), AIMessage(id="reply", content="Answered"),
        HumanMessage(id="next", content="continue")]
    async def branch(_):
        return {"label": "temporary_branch", "confidence": 1,
                "contains_constraints": False, "pending_operations": False, "mixed": False}
    runner = ContextEngine(classifier=branch, similarity=lambda a, b: 0)
    projection, state = await runner.prepare(rows)
    assert case["source"] in [message.id for message in projection]
    assert not state.get("branches")
    assert state["covered_message_ids"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [case for case in CASES if case["category"] == "branch"], ids=lambda c: c["id"])
async def test_labelled_branch_decisions(case):
    rows = [HumanMessage(id="anchor", content="research search"), AIMessage(id="anchor-a", content="Research underway"),
        HumanMessage(id=case["source"], content=case["text"])]
    if case.get("complete", True):
        rows.append(AIMessage(id="branch-answer", content="An answer"))
    if case.get("pending_tool"):
        rows.append(AIMessage(id="call", content="", tool_calls=[{"id": "c1", "name": "lookup", "args": {}}]))
    rows.append(HumanMessage(id="current", content="continue research"))
    async def classify(_):
        if case.get("error"):
            raise RuntimeError("classification unavailable")
        return case["classification"]
    runner = ContextEngine(classifier=classify, similarity=lambda a, b: case.get("similarity", .1))
    projection, state = await runner.prepare(rows)
    visible = case["source"] in [message.id for message in projection]
    assert visible == (case["expected"] == "retain")
    if not visible:
        assert state["branches"][0]["message_ids"] == [case["source"], "branch-answer"]


@pytest.mark.parametrize("case", [case for case in CASES if case["category"] == "usage"], ids=lambda c: c["id"])
def test_labelled_provider_usage(case):
    response = AIMessage(content="ok", usage_metadata=case.get("metadata"), response_metadata=case.get("provider", {}))
    record = usage_record(response, category=case["source"])
    for key, value in case["expected"].items():
        assert record[key] == value
    accumulated = record_usage({}, record)
    assert accumulated["usage"][case["source"]]["calls"] == 1
    assert "cost" in accumulated["usage"][case["source"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [case for case in CASES if case["category"] == "summary"], ids=lambda c: c["id"])
async def test_labelled_summary_source_validation(case):
    rows = conversation(count=8, body=2000)
    runner = engine(SummaryModel(invalid=case.get("invalid"), fail_at=case.get("fail_at")))
    original = [message.model_dump() for message in rows]
    projection, state = await runner.prepare(rows, manual=True)
    if case["expected"] == "commit":
        assert state["summary_version"] > 0
        assert set(state["covered_message_ids"]) == set(state["summary"]["source_message_ids"])
        assert set(case["sources"]) <= set(state["summary"]["source_message_ids"])
        assert "current" in [message.id for message in projection]
        assert state["summary"]["constraints"][0] == "Task step 0"
    else:
        assert not state.get("summary")
        assert state["covered_message_ids"] == []
        assert set(case["sources"]) <= set(state["coverage"]["pending_message_ids"])
    assert original == [message.model_dump() for message in rows]


@pytest.mark.asyncio
async def test_committed_summary_reused_after_answer_failure_without_recompression():
    rows, model = conversation(), SummaryModel()
    projection, first = await engine(model).prepare(rows, manual=True)
    calls = model.calls
    again, second = await engine(model).prepare(rows, context_state=first)
    assert model.calls == calls
    assert first["summary"] == second["summary"]
    assert [message.content for message in again] == [message.content for message in projection]


@pytest.mark.asyncio
async def test_governance_revision_invalidates_summary_and_forgotten_assistant_echoes():
    rows = conversation()
    _, state = await engine(SummaryModel()).prepare(rows, manual=True, scope={"governance_revision": "1"})
    # Keep the expanded input below hard budget, so this test examines invalidation.
    projection, changed = await engine(budget=100_000).prepare(rows, context_state=state,
        scope={"governance_revision": "2", "blocked_message_ids": ["u0"]})
    assert changed["covered_message_ids"] == []
    assert changed["last_invalidation"] == "source_forgotten_or_denied"
    assert "u0" not in [message.id for message in projection]
    assert "a0" not in [message.id for message in projection]
    assert not changed.get("summary")


@pytest.mark.asyncio
async def test_summary_revision_hash_prevents_stale_coverage():
    rows = conversation()
    _, state = await engine(SummaryModel()).prepare(rows, manual=True)
    rows[1] = rows[1].model_copy(update={"content": "Corrected task source"})
    _, changed = await engine(budget=100_000).prepare(rows, context_state=state)
    assert changed["covered_message_ids"] == []
    assert changed["last_invalidation"] == "source_revision_changed"


@pytest.mark.asyncio
async def test_only_indexed_tool_body_can_be_externalized():
    rows = [SystemMessage(id="sys", content="Stable"), HumanMessage(id="u", content="Search"),
        AIMessage(id="call", content="", tool_calls=[{"id": "c", "name": "search", "args": {}}]),
        ToolMessage(id="result", tool_call_id="c", content="x" * 30_000)]
    with pytest.raises(ContextRecoveryRequired):
        await engine().prepare(rows)
    projection, state = await engine().prepare(rows, scope={"ready_message_ids": ["result"],
        "source_refs": {"result": "history:stable-source"}})
    assert state["externalized"] == {"result": "history:stable-source"}
    assert projection[-1].tool_call_id == "c"
    assert "history:stable-source" in projection[-1].content
    assert rows[-1].content == "x" * 30_000


@pytest.mark.asyncio
async def test_completed_branch_is_searchable_in_original_and_can_be_reincluded():
    rows = [HumanMessage(id="u0", content="Research memory"), AIMessage(id="a0", content="Proceed"),
        HumanMessage(id="side", content="天气如何"), AIMessage(id="weather", content="晴天"),
        HumanMessage(id="continue", content="继续研究")]
    async def branch(_):
        return {"label": "temporary_branch", "confidence": 1,
                "contains_constraints": False, "pending_operations": False, "mixed": False}
    runner = ContextEngine(classifier=branch, similarity=lambda a, b: 0)
    projected, state = await runner.prepare(rows)
    assert "side" not in [message.id for message in projected]
    assert "side" in [message.id for message in rows]
    restored, state = await runner.prepare(rows, context_state=state, scope={"reincluded_turn_ids": ["side"]})
    assert "side" in [message.id for message in restored]
    assert state["branches"][0]["status"] == "restored"


@pytest.mark.asyncio
async def test_classification_cache_prevents_repeated_calls_on_tool_loop():
    rows = conversation(count=3, body=20)
    calls = []
    async def classify(payload):
        calls.append(payload["turn_id"])
        return {"label": "uncertain", "confidence": .99}
    runner = ContextEngine(classifier=classify, similarity=lambda a, b: 0)
    _, state = await runner.prepare(rows)
    initial = len(calls)
    await runner.prepare(rows, context_state=state)
    assert len(calls) == initial


@pytest.mark.asyncio
async def test_explicit_task_switch_is_idempotent_and_not_pruned():
    rows = conversation(count=2, body=20)
    rows[-1] = HumanMessage(id="switch", content="新任务：整理写作目录")
    _, first = await ContextEngine().prepare(rows)
    _, second = await ContextEngine().prepare(rows, context_state=first)
    assert first["main_task"]["version"] == second["main_task"]["version"] == 2
    assert first["main_task"]["goal"] == rows[-1].content


@pytest.mark.asyncio
async def test_cooldown_counts_true_user_turns_not_tool_iterations_and_manual_bypasses():
    rows = conversation(count=8, body=2000)
    state = {"last_compressed_turn": 8}
    projection, skipped = await engine(SummaryModel()).prepare(rows, context_state=state)
    assert skipped["last_result"]["reason"] == "cooldown"
    assert skipped["user_turn_count"] == 9
    _, manual = await engine(SummaryModel()).prepare(rows, context_state=state, manual=True)
    assert manual["summary_version"] > 0


@pytest.mark.asyncio
async def test_partial_batches_only_cover_committed_sources_and_never_retry_beyond_three():
    rows = conversation(count=12, body=2500)
    model = SummaryModel(fail_at=2)
    try:
        _, state = await engine(model, budget=11_000).prepare(rows)
    except ContextRecoveryRequired as exc:
        state = exc.state
    assert model.calls == 2
    covered = set(state["covered_message_ids"])
    assert covered and "current" not in covered
    assert covered == set(state["summary"]["source_message_ids"])
    assert set(state["coverage"]["pending_message_ids"]) & {"u8", "a8"}
    assert state["usage"]["summary"]["calls"] == 2


def test_unknown_usage_remains_unknown_across_calls_and_calibration_only_increases():
    one = usage_record(AIMessage(content="ok", usage_metadata={"input_tokens": 10,"output_tokens": 2,"total_tokens": 12}), category="answer")
    two = usage_record(AIMessage(content="ok"), category="answer")
    state = record_usage(record_usage({}, one), two)
    assert state["usage"]["answer"]["input_tokens"] is None
    assert state["usage"]["answer"]["cache_hit_tokens"] is None
    assert state["usage"]["answer"]["calls"] == 2
    assert TokenMeter.calibrated(1, 100, 200) == 2.2
    assert TokenMeter.calibrated(2.2, 100, 50) == 2.2


def test_tools_are_in_budget_with_stable_serialization_and_unknown_tokenizer_marked():
    rows = [HumanMessage(content="hello")]
    tools = [{"type": "function", "function": {"name": "lookup", "description": "d" * 50, "parameters": {"type": "object"}}}]
    meter = TokenMeter()
    assert meter.count(rows, tools)["input_tokens"] > meter.count(rows)["input_tokens"]
    assert meter.count(rows)["estimated"] is True
    assert stable_json({"b": 2, "a": 1}) == stable_json({"a": 1, "b": 2})


@pytest.mark.asyncio
async def test_forgotten_anchor_and_progress_are_invalidated_without_existing_summary():
    rows = conversation(count=2, body=20)
    _, old = await ContextEngine().prepare(rows)
    assert old["main_task"]["source_turn_id"] == "u0"
    _, changed = await ContextEngine().prepare(rows, context_state=old,
        scope={"blocked_message_ids": ["u0"]})
    assert changed["main_task"]["source_turn_id"] == "u1"
    assert changed["main_task"]["goal"] == "Task step 1"
    assert "Task step 0" not in changed["main_task"]["progress"]


@pytest.mark.asyncio
async def test_missing_branch_safety_fields_and_boolean_confidence_are_retained():
    rows = [HumanMessage(id="u0", content="main task"), AIMessage(id="a0", content="working"),
        HumanMessage(id="u1", content="weather today"), AIMessage(id="a1", content="sunny"),
        HumanMessage(id="u2", content="continue")]
    for classification in [{"label": "temporary_branch", "confidence": 1},
            {"label": "temporary_branch", "confidence": True,
             "contains_constraints": False, "pending_operations": False, "mixed": False}]:
        async def classify(_):
            return classification
        projection, state = await ContextEngine(classifier=classify, similarity=lambda a, b: 0).prepare(rows)
        assert "u1" in [message.id for message in projection]
        assert state["branches"] == []


@pytest.mark.asyncio
async def test_dynamic_system_block_follows_stable_instructions_summary_and_history():
    rows = conversation()
    rows[0] = SystemMessage(id="runtime-instructions", content="Fixed instructions")
    rows.insert(1, SystemMessage(id="runtime-context", content="Dynamic memory"))
    projection, state = await engine(SummaryModel()).prepare(rows, manual=True)
    assert state["summary_version"] > 0
    assert projection[0].id == "runtime-instructions"
    assert projection[1].id == "context-task-record"
    assert projection[-1].id == "runtime-context"
