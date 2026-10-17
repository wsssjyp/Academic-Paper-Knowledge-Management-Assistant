"""Compilation provenance and research citations remain separate; no sandbox RPCs."""
import copy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from app.agent.events import InMemoryEventSink
from app.agent.runtime.core import AgentRuntime, _historical_evidence
from app.workspaces.compilation_evidence import compilation_evidence


@pytest.fixture
def case():
    output = {"execution": {"run_id": "run", "user_id": "user", "project_id": "project"},
              "compile": {"exit_code": 0, "main_file": "main.tex", "version_id": "v1", "draft_revision": 0},
              "artifacts": [{"artifact_id": name, "name": name, "size_bytes": size, "media_type": mime}
                  for name, size, mime in [("pdf", 73418, "application/pdf"),
                                          ("log", 18412, "application/json"),
                                          ("zip", 2139, "application/zip")]]}
    output["evidence"] = compilation_evidence(output)
    state = {"control": {"run_id": "run", "project_id": "project", "structured_research": True},
             "thread_data": {"user_id": "user"}, "evidence": [],
             "receipts": [{"tool_name": "workspace_compile", "status": "ok", "output": output}],
             "final_answer": {"summary": "Compiled successfully", "claims": [
                 {"text": "Compilation exited with code 0", "evidence_id": "pdf"},
                 {"text": "Compiler diagnostics were saved", "evidence_id": "log"}],
                 "citations": [{"evidence_id": name} for name in ("pdf", "log", "zip")],
                 "artifacts": [{"artifact_id": "pdf", "name": "model-invented-name"}]}}
    runtime = object.__new__(AgentRuntime)
    runtime.events = InMemoryEventSink()
    return runtime, state


@pytest.mark.asyncio
async def test_real_failure_shape_normalizes_only_verified_artifact_references(case):
    runtime, state = case
    result = await runtime._validate_node(state)
    assert result["validation"] == {"valid": True, "invalid_citations": [], "evidence_count": 3}
    answer = result["final_answer"]
    assert {c["evidence_id"] for c in answer["citations"]} == {
        "workspace-compile:run:pdf", "workspace-compile:run:log", "workspace-compile:run:zip"}
    assert answer["claims"][0]["evidence_id"] == "workspace-compile:run:pdf"
    assert all(c["source_type"] == "workspace_compile" for c in answer["claims"])
    assert answer["artifacts"] == state["receipts"][0]["output"]["artifacts"]
    assert runtime.events.events[-1][0] == "answer.validated"
    assert runtime.events.events[-1][1]["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["unknown", "other_run", "other_user", "other_project",
                                      "other_tool", "failed_receipt", "untrusted_evidence", "missing_provenance"])
async def test_forged_or_unrelated_artifact_references_still_fail(case, mutation):
    runtime, state = case
    receipt = state["receipts"][0]
    if mutation == "unknown":
        state["final_answer"]["citations"].append({"evidence_id": "not-a-real-file"})
    elif mutation.startswith("other_") and mutation != "other_tool":
        key = {"other_run": "run_id", "other_user": "user_id", "other_project": "project_id"}[mutation]
        receipt["output"]["execution"][key] = "foreign"
    elif mutation == "other_tool":
        receipt["tool_name"] = "lookup"
    elif mutation == "failed_receipt":
        receipt["status"] = "error"
    elif mutation == "untrusted_evidence":
        state["evidence"] = receipt["output"]["evidence"]
        state["receipts"] = []
    else:
        del receipt["output"]["execution"]
    with pytest.raises(ValueError, match="unsupported evidence"):
        await runtime._validate_node(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", ["pdf", "workspace-compile:run:pdf"])
async def test_compilation_artifacts_cannot_support_proposed_experiments(case, reference):
    runtime, state = case
    state["final_answer"]["experiments"] = [{"title": "Unsupported research", "evidence_ids": [reference]}]
    with pytest.raises(ValueError, match="unsupported evidence"):
        await runtime._validate_node(state)


@pytest.mark.asyncio
async def test_paper_claim_cannot_explicitly_relabel_execution_as_research(case):
    runtime, state = case
    state["final_answer"]["claims"][0]["source_type"] = "paper"
    with pytest.raises(ValueError, match="unsupported evidence"):
        await runtime._validate_node(state)


@pytest.mark.asyncio
async def test_mixed_paper_evidence_and_compilation_keep_valid_research_contract(case):
    runtime, state = case
    state["evidence"] = [{"id": "paper-evidence", "type": "paper", "paper_id": "p1"}]
    state["final_answer"]["claims"].append({"text": "Paper result", "evidence_id": "paper-evidence"})
    state["final_answer"]["citations"].append({"evidence_id": "paper-evidence"})
    state["final_answer"]["experiments"] = [{"title": "Research proposal", "evidence_ids": ["paper-evidence"]}]
    result = await runtime._validate_node(state)
    assert result["validation"]["valid"]
    assert result["validation"]["evidence_count"] == 4


def test_execution_references_do_not_become_historical_paper_evidence(case):
    _, state = case
    citations = copy.deepcopy(state["receipts"][0]["output"]["evidence"])
    for citation in citations:
        citation["evidence_id"] = citation["id"]
    citations.append({"evidence_id": "paper-evidence", "type": "paper"})
    previous = SimpleNamespace(values={"messages": [AIMessage(content="done", additional_kwargs={
        "answer": {"citations": citations}})]})
    assert [e["id"] for e in _historical_evidence(previous)] == ["paper-evidence"]
