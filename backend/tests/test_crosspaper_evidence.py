import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import ToolMessage

from app.agent.runtime.references import ReferenceValidationError
from app.agent.subagents.crosspaper import bind_handoff, validate_answer_quotes
from app.config import settings
from app.mcp_tools.arguments import ChunkSearchArgs, SearchArgs
from app.mcp_tools.server import operation_arguments
from app.services.crosspaper_evidence import Assessment, EvidencePlan, RetrievalBudgetReached, retrieve_evidence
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
async def test_researcher_normal_entrypoint_collects_with_governed_mcp_calls(monkeypatch):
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
    model = ScriptedModel([
        AIMessage(content="", tool_calls=[{"name": TOOL_NAME, "args": plan.model_dump(),
                                          "id": "collect", "type": "tool_call"}]),
        AIMessage(content=findings.model_dump_json()),
        AIMessage(content="", tool_calls=[{"name": "search_chunks", "args": {"query": "stale"},
                                          "id": "stale", "type": "tool_call"}]),
        AIMessage(content=json.dumps(final)),
    ])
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
