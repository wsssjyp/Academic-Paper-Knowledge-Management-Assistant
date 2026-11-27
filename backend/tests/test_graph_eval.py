from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.maintenance import graph_eval
import hashlib


@pytest.mark.asyncio
async def test_paired_eval_uses_same_baseline_and_prioritizes_lineage_evidence(monkeypatch):
    @asynccontextmanager
    async def scope():
        yield "db"

    base = [{"chunk_id": "ordinary"}, {"chunk_id": "common"}]
    hybrid = AsyncMock(return_value=base)
    expand = AsyncMock(return_value=(base, {"status": "ready"}))
    lineage = AsyncMock(return_value=({"status": "ready"}, [{"chunk_id": "claim"}, {"chunk_id": "common"}]))
    monkeypatch.setattr(graph_eval, "session_scope", scope)
    monkeypatch.setattr(graph_eval.vector_store, "hybrid_search", hybrid)
    monkeypatch.setattr(graph_eval, "expand_chunks", expand)
    monkeypatch.setattr(graph_eval, "read_lineage", lineage)
    case = graph_eval.Case(id="one", category="lineage", query="question", anchor_paper_id="anchor",
                           evidence_ids=["claim", "common"])
    result = await graph_eval.evaluate_case(case, "g2", 2)
    hybrid.assert_awaited_once_with("db", "question", 2)
    expand.assert_awaited_once_with("db", base, 2, generation="g2", query="question")
    assert result["baseline"]["recall"] == 0.5
    assert result["baseline"]["missed_evidence_ids"] == ["claim"]
    assert result["graph"]["chunk_ids"] == ["claim", "common"]
    assert graph_eval.summarize([result])["relations"]["graph_recall"] == 1


def test_empty_labels_are_unscored_and_answerable_cases_require_labels():
    result = graph_eval.score(["returned"], [])
    assert result["recall"] is None
    with pytest.raises(ValidationError, match="answerable cases require"):
        graph_eval.Case(id="one", category="fact", query="question", evidence_ids=[])
    with pytest.raises(ValidationError, match="unique"):
        graph_eval.Case(id="one", category="fact", query="question", evidence_ids=["same", "same"])


def reviewed_dataset():
    dataset = graph_eval.Dataset(corpus_snapshot="fixture", cases=[graph_eval.Case(
        id=f"{category}-{i}", category=category, query=f"{category} question {i}",
        anchor_paper_id="anchor" if category in {"lineage", "comparison"} else None,
        evidence_ids=[] if category == "unanswerable" else ["evidence"])
        for category, count in graph_eval.MINIMUMS.items() for i in range(count)])
    return dataset, {"dataset_sha256": hashlib.sha256(dataset.model_dump_json().encode()).hexdigest(),
        "status": "approved", "held_out": True, "author_id": "author", "reviewer_id": "independent",
        "cases": [{"case_id": case.id, "decision": "accepted", "expected_answer": "rubric"} for case in dataset.cases],
        "evidence_sha256": {"evidence": "hash"}}


@pytest.mark.parametrize("change", [{"held_out": False}, {"status": "pending"}, {"reviewer_id": "author"},
    {"dataset_sha256": "changed"}, {"evidence_sha256": {}}, {"cases": []}])
def test_formal_evaluation_rejects_unreviewed_self_reviewed_or_changed_sets(change):
    dataset, review = reviewed_dataset()
    graph_eval.require_formal_review(dataset, review)
    with pytest.raises(ValueError):
        graph_eval.require_formal_review(dataset, {**review, **change})


@pytest.mark.asyncio
async def test_formal_evaluation_checks_source_revision_before_retrieval(monkeypatch):
    dataset, review = reviewed_dataset()
    @asynccontextmanager
    async def scope():
        yield type("Session", (), {"execute": AsyncMock(return_value=[("evidence", "changed text")])})()
    monkeypatch.setattr(graph_eval, "session_scope", scope)
    hybrid = AsyncMock()
    monkeypatch.setattr(graph_eval.vector_store, "hybrid_search", hybrid)
    with pytest.raises(ValueError, match="changed"):
        await graph_eval.run(dataset, 4, "g", review=review)
    hybrid.assert_not_awaited()


@pytest.mark.asyncio
async def test_query_only_evaluation_does_not_leak_labeled_anchor(monkeypatch):
    @asynccontextmanager
    async def scope():
        yield "db"
    monkeypatch.setattr(graph_eval, "session_scope", scope)
    monkeypatch.setattr(graph_eval.vector_store, "hybrid_search", AsyncMock(return_value=[]))
    monkeypatch.setattr(graph_eval, "expand_chunks", AsyncMock(return_value=([], {"status": "ready"})))
    lineage = AsyncMock()
    monkeypatch.setattr(graph_eval, "read_lineage", lineage)
    case = graph_eval.Case(id="one", category="lineage", query="question", anchor_paper_id="gold-anchor", evidence_ids=["gold"])
    result = await graph_eval.evaluate_case(case, "g2", 4, use_anchor=False)
    lineage.assert_not_awaited()
    assert result["anchor_provided"] is False


@pytest.mark.asyncio
async def test_report_records_reranking_pipeline_without_losing_completed_results(monkeypatch):
    question = graph_eval.Case(id="one", category="fact", query="question", evidence_ids=["source"])
    monkeypatch.setattr(graph_eval, "validate_corpus", AsyncMock())
    row = {"id": "one", "category": "fact", "baseline": {"recall": 1, "elapsed_ms": 1},
           "graph": {"recall": 1, "elapsed_ms": 2, "incremental_ms": 1, "status": ["ready"]}}
    monkeypatch.setattr(graph_eval, "evaluate_case", AsyncMock(return_value=row))
    monkeypatch.setattr(graph_eval.settings, "rerank_enabled", True)
    report = await graph_eval.run(graph_eval.Dataset(corpus_snapshot="fixture", cases=[question]), 4, "quality")
    assert report["retrieval_pipeline"]["rerank_enabled"] is True
    assert report["retrieval_pipeline"]["rerank_model"] == "qwen3.7-text-rerank"
    assert report["cases"] == [row]
