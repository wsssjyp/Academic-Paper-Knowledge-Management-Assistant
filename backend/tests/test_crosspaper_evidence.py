import asyncio
import json
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import ToolMessage

from app.agent.runtime.references import ReferenceValidationError
from app.agent.subagents.crosspaper import (
    assessment_messages, bind_handoff, numbered_view, parse_assessment, validate_answer_quotes,
)
from app.config import settings
from app.mcp_tools.arguments import ChunkSearchArgs, SearchArgs
from app.mcp_tools.server import operation_arguments
from app.services.crosspaper_evidence import (
    ASSESSMENT_CHARS, EXCERPT_V2, FINAL_CHARS, INCREMENTAL_V2, OPTIMIZED_STRATEGY,
    Assessment, EvidencePlan, QueryFailed,
    RetrievalBudgetReached, retrieve_evidence,
)
from app.services.vector_store import VectorStore


def evidence(chunk_id, text):
    return {"type": "chunk", "id": chunk_id, "chunk_id": chunk_id,
            "paper_id": chunk_id.split(":")[0], "snippet": text, "metadata": {}}


def proof(source, quote=None):
    return {key: source[key] for key in ("chunk_id", "paper_id")} | {"quote": quote or source["snippet"]}


def batch(rows, *, graph="ready", fused=None):
    ids = [row["chunk_id"] for row in rows]
    return {"evidence": rows, "retrieval_trace": {
        "ranked": ids, "fused": ids if fused is None else fused, "graph_status": graph}}


def assessment(*findings):
    return Assessment.model_validate({"findings": findings})


@pytest.mark.asyncio
async def test_frozen_case_three_keeps_survey_definition_displaced_by_graph():
    data = Path(__file__).resolve().parents[2] / "docs/testing"
    frozen = json.loads((data / "phase27-crosspaper12-rerank-retrieval-2026-11-27.json").read_text(encoding="utf-8"))
    review = json.loads((data / "phase27-crosspaper12-review.json").read_text(encoding="utf-8"))
    case = next(row for row in frozen["cases"] if row["id"] == "cross-paper-03")
    rubric = next(row for row in review["cases"] if row["case_id"] == case["id"])
    definition = next(row["source_excerpt"] for row in rubric["sources"] if row["evidence_id"] == "survey:p02")
    quote = "By minimally altering the inference pipeline, this approach incurs no additional training cost"
    assert quote in definition
    baseline, fused = case["baseline"]["chunk_ids"], case["graph"]["chunk_ids"]
    assert "survey:p02" in baseline and "survey:p02" not in fused
    assert "regional:p05" not in baseline + fused
    rows = [evidence(key, definition if key == "survey:p02" else "Unjudged frozen candidate")
            for key in dict.fromkeys([*baseline, *fused])]
    plan = EvidencePlan(question="Compare CLIP-RC and the training-free survey", needs=[
        {"fact": "CLIP-RC training schedule", "query": "How is CLIP-RC trained?"},
        {"fact": "The survey's training-free definition", "query": "What is training-free?"}])

    async def assess(plan, visible, previous):
        matching = [row for row in visible if row["chunk_id"] == "survey:p02"]
        return assessment({"need": 1, "status": "missing"}, {
            "need": 2, "status": "supported", "proofs": [proof(matching[0], quote)]} if matching
            else {"need": 2, "status": "missing"})

    search = AsyncMock(return_value=batch(rows, fused=fused))
    old = await retrieve_evidence(plan, search, assess, variant="baseline")
    new = await retrieve_evidence(plan, search, assess, variant="selection")
    assert old["trace"]["visible_chunk_ids"] == fused
    assert "survey:p02" in new["trace"]["visible_chunk_ids"]
    assert [row["status"] for row in new["coverage"]] == ["missing", "supported"]
    assert new["coverage"][1]["sources"][0]["quote"] == quote
    assert new["trace"]["additional_rounds"] == 0


@pytest.mark.asyncio
async def test_three_paper_comparison_uses_independent_queries_and_stops_on_complete():
    papers = ["a", "b", "c"]
    plan = EvidencePlan(question="Compare three papers", needs=[
        {"fact": f"Training setting of {paper}", "query": f"training setting {paper}", "paper_id": paper}
        for paper in papers])
    rows = [evidence(f"{paper}:p1", f"Training setup in {paper}: the reported run takes three epochs.") for paper in papers]
    search = AsyncMock(side_effect=[batch([row], graph="graph_unavailable") for row in rows])
    assess = AsyncMock(return_value=assessment(*[
        {"need": i, "status": "supported", "proofs": [proof(row)]} for i, row in enumerate(rows, 1)]))
    result = await retrieve_evidence(plan, search, assess)
    assert [call.kwargs["paper_id"] for call in search.await_args_list] == papers
    assert [item["paper_id"] for item in result["evidence"]] == papers
    assert result["stop_reason"] == "complete" and result["trace"]["additional_rounds"] == 0


@pytest.mark.asyncio
async def test_two_followup_rounds_and_verified_bridge_terms_only():
    anchor = evidence("a:p1", "Architecture Alpha is the documented base model.")
    experiment = evidence("b:p2", "We used two epochs with a batch size of 32.")
    plan = EvidencePlan(question="Trace a connection and two settings", needs=[
        {"fact": "Find antecedent", "query": "related architecture", "bridge": True},
        {"fact": "Training setup", "query": "training setup", "paper_id": "b"},
        {"fact": "Unknown evaluation subset", "query": "evaluation subset", "paper_id": "c"}])
    search = AsyncMock(side_effect=[batch([anchor]), batch([]), batch([]),
        batch([anchor]), batch([experiment], graph="graph_unavailable"), batch([]), batch([])])
    proposals = [
        {"need": 1, "status": "missing", "direct_query": "trace base model",
         "bridge_terms": ["Architecture Alpha", "Fabricated Beta"]},
        {"need": 2, "status": "missing", "direct_query": "training epochs"},
        {"need": 3, "status": "missing", "direct_query": "test subset"}]
    assess = AsyncMock(side_effect=[assessment(*proposals), assessment(
        {"need": 1, "status": "supported", "proofs": [proof(anchor)]},
        {"need": 2, "status": "missing", "direct_query": "epochs and batch parameters"},
        {"need": 3, "status": "missing", "direct_query": "held-out split"}),
        assessment({"need": 1, "status": "missing"}, {"need": 2, "status": "missing"})])
    result = await retrieve_evidence(plan, search, assess)
    calls = result["trace"]["queries"]
    assert [row["round"] for row in calls] == [0, 0, 0, 1, 1, 2, 2]
    assert "Architecture Alpha" in calls[4]["query"] and "Fabricated Beta" not in calls[4]["query"]
    assert calls[4]["bridge"] and calls[4]["paper_id"] is None
    assert result["stop_reason"] == "no_new_evidence"
    assert result["coverage"][0]["status"] == "supported"


@pytest.mark.asyncio
async def test_conflict_and_budget_keep_verified_original_quotes():
    one = evidence("a:p1", "We trained the full model for two epochs.")
    two = evidence("a:p2", "We trained the full model for exactly four epochs.")
    plan = EvidencePlan(question="Check epochs and data", needs=[
        {"fact": "Number of epochs", "query": "epochs", "paper_id": "a"},
        {"fact": "Dataset split", "query": "evaluated subset", "paper_id": "b"}])
    search = AsyncMock(side_effect=[batch([one, two]), batch([]), RetrievalBudgetReached])
    assess = AsyncMock(return_value=assessment(
        {"need": 1, "status": "conflict", "proofs": [proof(one), proof(two)]},
        {"need": 2, "status": "missing", "direct_query": "train validation divisions",
         "proofs": [proof(one)]}))
    result = await retrieve_evidence(plan, search, assess)
    assert result["stop_reason"] == "budget_exhausted"
    assert [row["status"] for row in result["coverage"]] == ["conflict", "missing"]
    assert len(result["coverage"][0]["sources"]) == 2
    handoff = bind_handoff({"status": "ready", "gaps": [], "evidence_ids": ["not-selected"]},
        result, result["evidence"])
    assert handoff["evidence_ids"] == ["a:p1", "a:p2"]
    assert handoff["gaps"] == ["Dataset split"]


@pytest.mark.asyncio
async def test_scoping_and_visible_text_are_required_for_proof():
    visible = evidence("a:p1", "x" * 2400 + "The sealed conclusion.")
    plan = EvidencePlan(question="Check evidence", needs=[
        {"fact": "Sealed conclusion", "query": "unrelated"}, {"fact": "Paper b setup", "query": "setup", "paper_id": "b"}])
    assess = AsyncMock(return_value=assessment(
        {"need": 1, "status": "supported", "proofs": [proof(visible, "The sealed conclusion.")]},
        {"need": 2, "status": "supported", "proofs": [proof(evidence("a:p2", "Not the right paper."))]}))
    result = await retrieve_evidence(plan, AsyncMock(side_effect=[batch([visible]), batch([])]), assess)
    assert all(item["status"] == "missing" for item in result["coverage"])


def test_main_claims_require_reviewed_visible_verbatim_quotes():
    source = evidence("a:p1", "We trained for two epochs.")
    source.update(source_type="crosspaper_evidence", metadata={"quotes": [source["snippet"]]})
    answer = {"citations": [{"evidence_id": "a:p1"}], "claims": [
        {"text": "Two epochs", "evidence_id": "a:p1", "evidence_quotes": [proof(source)]}]}
    message = ToolMessage(name="review_subagent", tool_call_id="review", content=json.dumps(source))
    validate_answer_quotes(answer, [source], [message])
    with pytest.raises(ReferenceValidationError):
        validate_answer_quotes(answer, [source], [])
    answer["claims"][0]["evidence_quotes"][0]["paper_id"] = "b"
    with pytest.raises(ReferenceValidationError):
        validate_answer_quotes(answer, [source], [message])


def test_opt_in_mcp_flags_preserve_persisted_operation_arguments():
    prior = {"query": "example", "paper_id": None, "k": 4}
    assert operation_arguments("search_chunks", ChunkSearchArgs(**prior)) == prior
    assert operation_arguments("search_chunks", ChunkSearchArgs(**prior, candidate_pool=True)) == {
        **prior, "candidate_pool": True}
    assert operation_arguments("paper_search", SearchArgs(query="example", k=4)) == {"query": "example", "k": 4}


@pytest.mark.asyncio
@pytest.mark.parametrize("optimized", [False, True])
async def test_researcher_normal_entrypoint_collects_with_governed_mcp_calls(monkeypatch, optimized):
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agent.runtime.core import AgentRuntime
    from app.agent.subagents.crosspaper import TOOL_NAME, register_crosspaper_tool
    from app.agent.tools.capabilities import ToolRegistry, ToolSpec
    from test_phase22_runtime import ScriptedModel

    monkeypatch.setattr(settings, "crosspaper_evidence_enabled", True)
    monkeypatch.setattr(settings, "context_management_enabled", False)
    sources = {"a": evidence("a:p1", "The original model is trained for two epochs."),
               "b": evidence("b:p2", "The comparison method uses no additional training.")}
    plan = EvidencePlan(question="Compare the two papers' training settings", needs=[
        {"fact": "Original model training settings", "query": "training epochs", "paper_id": "a"},
        {"fact": "No extra training in comparison", "query": "no additional training", "paper_id": "b"}])
    findings = assessment(*[{"need": index, "status": "supported", "proofs": [proof(source)]}
                            for index, source in enumerate(sources.values(), 1)])
    final = {"summary": "Comparison with original quotes", "status": "ready",
             "deliverables": [{"title": "Comparison", "kind": "evidence", "content": "See the cited sources."}]}
    collect_call = {"name": TOOL_NAME, "args": plan.model_dump(), "id": "collect", "type": "tool_call"}
    stale_call = {"name": "search_chunks", "args": {"query": "stale"}, "id": "stale", "type": "tool_call"}
    if optimized:
        numbered = {"findings": [{"need": index, "status": "supported", "proofs": [f"E{index}"]}
                                 for index in (1, 2)]}
        script = [AIMessage(content="", tool_calls=[collect_call, stale_call]),
                  AIMessage(content=json.dumps(numbered)),
                  AIMessage(content=json.dumps({"summary": final["summary"]}))]
    else:
        script = [AIMessage(content="", tool_calls=[collect_call]), AIMessage(content=findings.model_dump_json()),
                  AIMessage(content="", tool_calls=[stale_call]), AIMessage(content=json.dumps(final))]
    model = ScriptedModel(script)
    calls = []

    async def remote(args, context):
        calls.append((args.paper_id, context.allowed_tools, context.read_only_scope))
        assert args.candidate_pool and not args.bridge
        return batch([sources[args.paper_id]])

    registry = ToolRegistry()
    registry.register(ToolSpec(name="search_chunks", description="MCP chunk search", args_schema=ChunkSearchArgs,
        handler=remote, remote=True))
    register_crosspaper_tool(registry)
    runtime = AgentRuntime(graph_kind="subagent", model=model, tools=registry, checkpointer=InMemorySaver())
    result = await runtime.invoke(run_id="child", root_run_id="root", thread_id="test-thread", user_id="test-user",
        goal=plan.question, read_only_scope=True, research_options={"retrieval_top_k": 4},
        crosspaper_strategy=OPTIMIZED_STRATEGY if optimized else None,
        subtask_scope={"subtask_id": "child", "specialist_role": "researcher", "skill_pins": [],
                       "output_dir": "/tasks/root/child/output"})
    assert calls == [("a", ["search_chunks"], True), ("b", ["search_chunks"], True)]
    assert result["budget_state"]["tool_calls"] == 3
    assert result["receipts"][-1]["status"] == "skipped"
    assert result["final_answer"]["handoff"]["evidence_ids"] == ["a:p1", "b:p2"]
    assert result["control"]["crosspaper_collected"] and runtime._allowed_tools(result["control"]) == set()


@pytest.mark.asyncio
async def test_sparse_only_never_enters_dense_embedding_path(monkeypatch):
    monkeypatch.setattr(settings, "retrieval_mode", "sparse_only")
    monkeypatch.setattr(settings, "rerank_enabled", False)
    store = object.__new__(VectorStore)
    store._collection = "fixture"
    store._client = SimpleNamespace(collection_exists=lambda _: True)
    store._embed_texts = AsyncMock(side_effect=AssertionError("No embedding in sparse_only"))
    store._sparse_search = AsyncMock(return_value=[{"chunk_id": "a:p1", "paper_id": "a", "content": "original"}])
    session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: ["a"])))
    trace = {}
    assert (await store.hybrid_search(session, "source", 4, paper_id="a", trace=trace))[0]["chunk_id"] == "a:p1"
    assert trace["dense_query_attempts"] == 0 and trace["mode"] == "sparse_only"
    store._embed_texts.assert_not_awaited()


@pytest.mark.asyncio
async def test_parallel_queries_overlap_fill_two_slots_and_merge_in_plan_order():
    plan = EvidencePlan(question="Compare papers", needs=[
        {"fact": f"setting {paper}", "query": f"setting {paper}", "paper_id": paper} for paper in "abcd"])
    first_started, third_finished = asyncio.Event(), asyncio.Event()
    active, peak, completed = 0, 0, []

    async def search(*, query, paper_id, bridge, index):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            if index == 0:
                first_started.set()
                await asyncio.wait_for(third_finished.wait(), 2)
            elif index == 1:
                await first_started.wait()
                raise QueryFailed("service_unavailable")
            elif index == 2:
                third_finished.set()
            completed.append(index)
            return batch([evidence(f"{paper_id}:p1", f"Setting of paper {paper_id} is twenty epochs.")])
        finally:
            active -= 1

    result = await retrieve_evidence(plan, search, AsyncMock(return_value=assessment(
        {"need": 1, "status": "missing"})), strategy=OPTIMIZED_STRATEGY)
    assert peak == 2 and completed.index(2) < completed.index(0) and active == 0
    assert [query["index"] for query in result["trace"]["queries"]] == list(range(4))
    assert result["coverage"][1]["reason"] == "query_failed"
    assert [row["paper_id"] for row in result["evidence"]] == ["a", "c", "d"]


@pytest.mark.asyncio
async def test_parallel_budget_admits_the_first_query_and_cancels_after_a_midflight_stop():
    plan = EvidencePlan(question="Compare", needs=[
        {"fact": str(i), "query": str(i)} for i in range(4)])
    admitted, dispatched = [], []

    @asynccontextmanager
    async def prepare(**args):
        index = args["index"]
        admitted.append(index)
        if index:
            raise RetrievalBudgetReached

        async def call():
            dispatched.append(index)
            return batch([evidence("a:p1", "The method uses no extra training.")])

        yield call

    checked = AsyncMock(return_value=assessment({"need": 1, "status": "missing"}))
    result = await retrieve_evidence(plan, None, checked, prepare_search=prepare, strategy=OPTIMIZED_STRATEGY)
    assert admitted == [0, 1] and dispatched == [0]
    assert result["stop_reason"] == "budget_exhausted" and checked.await_count == 1

    started, drained = asyncio.Event(), asyncio.Event()

    async def search(*, query, paper_id, bridge, index):
        if index == 0:
            try:
                started.set()
                await asyncio.Future()
            finally:
                drained.set()
        await started.wait()
        raise RetrievalBudgetReached

    result = await asyncio.wait_for(retrieve_evidence(plan, search, checked, strategy=OPTIMIZED_STRATEGY), 2)
    assert result["stop_reason"] == "budget_exhausted" and drained.is_set()
    assert [call["error"] for call in result["trace"]["queries"]] == ["cancelled", "budget_exhausted"]


@pytest.mark.asyncio
async def test_parallel_external_cancel_drains_both_calls():
    plan = EvidencePlan(question="Compare", needs=[{"fact": "first", "query": "first"}, {"fact": "second", "query": "second"}])
    started, finished, both = [], [], asyncio.Event()

    async def search(*, query, paper_id, bridge, index):
        started.append(index)
        if len(started) == 2:
            both.set()
        try:
            await asyncio.Future()
        finally:
            finished.append(index)

    task = asyncio.create_task(retrieve_evidence(plan, search, AsyncMock(), strategy=OPTIMIZED_STRATEGY))
    await asyncio.wait_for(both.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(finished) == [0, 1]


@pytest.mark.asyncio
async def test_numbered_assessment_only_accepts_visible_exact_quotes_and_keeps_pdf_layout():
    text = ("The authors do not pre-train. However, this holds only in the inductive setup.\n\n"
            "Dataset | Iterations\nVOC 2012 | 40K\nContext | 40K\nCOCO-Stuff | 80K\n"
            "The trans-\nformer head is frozen.")
    source = evidence("a:p1", text)
    source["metadata"].update(source_start=22, source_sha256=sha256(("x" * 22 + text).encode()).hexdigest())
    wrong = evidence("b:p1", "This article does report additional training.")
    plan = EvidencePlan(question="Check PDF", needs=[
        {"fact": "Training under the inductive setting", "query": "inductive train", "paper_id": "a"},
        {"fact": "Iteration counts", "query": "40K iterations", "paper_id": "a"},
        {"fact": "Wrong attribution", "query": "training", "paper_id": "a"},
        {"fact": "Invented reference", "query": "invented"},])

    async def assess(plan, visible, previous):
        assert len({(row["paper_id"], row["chunk_id"], row["start"], row["end"]) for row in visible}) == len(visible)
        assert sum(len(row["text"] + row["before"] + row["after"]) for row in visible) <= ASSESSMENT_CHARS
        for row in visible:
            raw = "x" * 22 + text if row["paper_id"] == "a" else wrong["snippet"]
            assert row["text"] == raw[row["start"]:row["end"]]
            assert row["sha256"] == sha256(row["text"].encode()).hexdigest()
        pair = next(row for row in visible if "do not pre-train. However," in row["text"])
        table = next(row for row in visible if "COCO-Stuff | 80K" in row["text"] and "trans-\nformer" in row["text"])
        foreign = next(row for row in visible if row["paper_id"] == "b")
        refs, previous = numbered_view(visible, previous)
        return parse_assessment(json.dumps({"findings": [
            {"need": 1, "status": "supported", "proofs": [pair["evidence_id"]]},
            {"need": 2, "status": "supported", "proofs": [table["evidence_id"]]},
            {"need": 3, "status": "supported", "proofs": [foreign["evidence_id"]]},
            {"need": 4, "status": "supported", "proofs": ["E999"]},
        ]}), references=refs, previous=previous)

    result = await retrieve_evidence(plan, AsyncMock(return_value=batch([source, wrong])), assess,
                                     strategy=OPTIMIZED_STRATEGY)
    assert [row["status"] for row in result["coverage"]] == ["supported", "supported", "missing", "missing"]
    assert sum(len(row["snippet"]) for row in result["evidence"]) <= FINAL_CHARS
    assert "trans-\nformer" in result["coverage"][1]["sources"][0]["quote"]


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate", [False, True])
async def test_incremental_assessment_checks_new_conflict_and_skips_duplicate_windows(duplicate):
    first = evidence("a:p1", "The report says the method uses twenty training epochs.")
    conflict = evidence("a:p2", "The report says the method uses forty training epochs.")
    plan = EvidencePlan(question="Check training", needs=[
        {"fact": "Number of training epochs", "query": "training epochs", "paper_id": "a"},
        {"fact": "Dataset split", "query": "datasets", "paper_id": "a"}])
    search = AsyncMock(side_effect=[batch([first]), batch([]), batch([first if duplicate else conflict]), batch([])])
    seen = []

    async def assess(plan, visible, previous):
        refs, coverage = numbered_view(visible, previous)
        prompt = assessment_messages(plan, visible, previous, numbered=True, incremental=bool(previous))
        payload = json.loads(prompt[-1].content)
        seen.append(payload)
        identifier = visible[0]["evidence_id"]
        if len(seen) == 1:
            findings = [{"need": 1, "status": "supported", "proofs": [identifier]},
                        {"need": 2, "status": "missing", "direct_query": "held-out split"}]
        else:
            assert [need["need"] for need in payload["needs"]] == [2]
            assert {row["chunk_id"] for row in visible} == {"a:p2"}
            assert payload["previous_quotes"]["P1"]["quote"] == first["snippet"]
            findings = [{"need": 1, "status": "conflict", "proofs": ["P1", identifier]},
                        {"need": 2, "status": "missing", "direct_query": " HELD-OUT  SPLIT "}]
        return parse_assessment(json.dumps({"findings": findings}), references=refs, previous=coverage)

    result = await retrieve_evidence(plan, search, assess, strategy=OPTIMIZED_STRATEGY)
    if duplicate:
        assert len(seen) == 1 and result["stop_reason"] == "no_new_visible_text"
    else:
        assert len(seen) == 2 and result["stop_reason"] == "no_grounded_query"
        assert result["coverage"][0]["status"] == "conflict"
        assert [row["quote"] for row in result["coverage"][0]["sources"]] == [first["snippet"], conflict["snippet"]]


@pytest.mark.asyncio
async def test_restored_numbered_cache_charges_once_and_content_or_need_changes_reassess():
    from langchain_core.messages import AIMessage
    from langgraph.store.memory import InMemoryStore

    from app.agent.events import InMemoryEventSink
    from app.agent.governance import Governance, RunBudget
    from app.agent.subagents.crosspaper import TOOL_NAME, collect
    from app.agent.tools.capabilities import ToolContext, ToolSpec
    from app.reliability.retry import call_scope

    row = evidence("a:p1", "The method uses twenty training epochs.")
    plan = EvidencePlan(question="Check epochs", needs=[{"fact": "Epoch count", "query": "epochs"}])
    response = AIMessage(content='{"findings":[{"need":1,"status":"supported","proofs":["E1"]}]}',
        usage_metadata={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140})
    events = InMemoryEventSink()
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=response))

    async def search(args, context):
        return batch([row])

    spec = ToolSpec(name="search_chunks", description="Search", args_schema=ChunkSearchArgs, handler=search, remote=True)
    runtime = SimpleNamespace(_allowed_tools=lambda control: {TOOL_NAME}, store=InMemoryStore(), events=events,
                              model=model, tools={"search_chunks": spec})
    state = {"control": {"crosspaper_strategy": OPTIMIZED_STRATEGY}}
    context = ToolContext(run_id="child", tool_call_id="collect", user_id="owner")
    budgets = []

    async def execute(current_plan, current_context=context):
        budget = RunBudget(iterations=1, max_iterations=3, max_tool_calls=4)
        budgets.append(budget)
        with call_scope(10):
            return await collect(runtime, state, Governance(budget=budget), current_plan, current_context)

    first = await execute(plan)
    second = await execute(plan)
    assert first == second and model.ainvoke.await_count == 1
    assert all(budget.iterations == 2 and budget.tokens == 140 and budget.tool_calls == 1 for budget in budgets)
    assert events.events[-1][1]["assessments"][0]["cache_hit"]
    assert events.events[-1][1]["assessments"][0]["calls"] == 0

    row["snippet"] = "The method uses forty training epochs."
    assert (await execute(plan))["coverage"][0]["sources"][0]["quote"] == row["snippet"]
    await execute(plan.model_copy(update={"question": "Check epoch counts in the original paper"}))
    await execute(plan, context.model_copy(update={"tool_call_id": "different-task"}))
    assert model.ainvoke.await_count == 4


@pytest.mark.asyncio
async def test_context_capacity_keeps_joint_quotes_and_never_reschedules_verified_needs():
    rows = [evidence(f"p{i}:a", f"Independent reported result number {i}.") for i in range(5)]
    plan = EvidencePlan(question="Check five facts", needs=[
        {"fact": f"Reported result {i}", "query": "results"} for i in range(5)])
    search = AsyncMock(return_value=batch(rows))
    assess = AsyncMock(return_value=assessment(*[
        {"need": index, "status": "supported", "proofs": [proof(row)], "direct_query": "more evidence"}
        for index, row in enumerate(rows, 1)]))
    result = await retrieve_evidence(plan, search, assess, strategy=OPTIMIZED_STRATEGY)
    assert result["stop_reason"] == "context_limit"
    assert [item["reason"] for item in result["coverage"] if item["status"] == "missing"] == ["context_limit"]
    assert len(result["evidence"]) == 4 and search.await_count == 1 and assess.await_count == 1


@pytest.mark.asyncio
async def test_source_slots_are_distinct_from_quote_slots_and_diagnostics_are_opt_in():
    plan = EvidencePlan(question="Find study outcomes", needs=[{"fact": "Study outcomes", "query": "outcomes"}])
    rows = [evidence(f"study-{i}:p1", f"Study {i} outcomes included a clinical observation. "
        f"Study {i} documented the observation in a second experiment. "
        f"Study {i} outcomes and methods were published in the third protocol.") for i in range(24)]

    async def assess(_plan, visible, previous):
        assert len(visible) > 20
        assert len({row["chunk_id"] for row in visible}) == 20
        assert sum(len(row["before"] + row["text"] + row["after"]) for row in visible) <= ASSESSMENT_CHARS
        return assessment({"need": 1, "status": "missing"})

    result = await retrieve_evidence(plan, AsyncMock(return_value=batch(rows)), assess, strategy=EXCERPT_V2)
    assert "diagnostics" not in result["trace"]


@pytest.mark.asyncio
async def test_incremental_v2_expands_unshown_text_from_the_same_window_before_searching(monkeypatch):
    monkeypatch.setattr("app.services.crosspaper_evidence.MAX_NUMBERED_QUOTES", 1)
    first = "The protocol defines the baseline and reports the controls used by the authors in all previous experiments."
    second = "The protocol reports forty training epochs and describes the intact measurement for the final experiment."
    row = evidence("a:p2", f"{first} {second}")
    plan = EvidencePlan(question="Check training", needs=[{"fact": "protocol", "query": "protocol", "paper_id": "a"}])
    search = AsyncMock(return_value=batch([row]))
    rounds = []

    async def assess(_plan, visible, previous):
        quote = visible[0]["text"]
        rounds.append(quote)
        refs, prior = numbered_view(visible, previous)
        identifiers = ["E999"] if len(rounds) == 1 else [visible[0]["evidence_id"]]
        return parse_assessment(json.dumps({"findings": [{"need": 1, "status": "supported", "proofs": identifiers}]}),
                                references=refs, previous=prior)

    result = await retrieve_evidence(plan, search, assess, strategy=INCREMENTAL_V2, diagnostics=True)
    assert rounds == [first, second] and search.await_count == 1
    assert result["coverage"][0]["sources"][0]["quote"] == second
    first_round, second_round = result["trace"]["diagnostics"]["assessments"]
    assert first_round["facts"][0]["step"] == "citation_validation_failed"
    assert second_round["expanded_existing"] and second_round["facts"][0]["step"] == "verified"


@pytest.mark.asyncio
async def test_incremental_v2_checks_new_conflict_against_checked_old_proof():
    rows = [evidence("a:p1", "The protocol reports forty training epochs."),
            evidence("a:p2", "The extended protocol reports sixty training epochs.")]
    plan = EvidencePlan(question="Check conflicting durations and seeds", needs=[
        {"fact": "Training epochs", "query": "training duration", "paper_id": "a"},
        {"fact": "Random seeds", "query": "random seeds", "paper_id": "a"}])
    search = AsyncMock(side_effect=[batch(rows[:1]), batch([]), batch(rows[1:])])
    assessments = [assessment({"need": 1, "status": "supported", "proofs": [proof(rows[0])]},
                              {"need": 2, "status": "missing", "direct_query": "seed appendix"}),
                   assessment({"need": 1, "status": "conflict", "proofs": list(map(proof, rows))},
                              {"need": 2, "status": "missing"})]
    result = await retrieve_evidence(plan, search, AsyncMock(side_effect=assessments), strategy=INCREMENTAL_V2)
    assert [source["chunk_id"] for source in result["coverage"][0]["sources"]] == ["a:p1", "a:p2"]
    assert result["coverage"][0]["status"] == "conflict"
