"""Cross-document gold ownership, complete retrieval and source-bound fixtures."""
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.maintenance import graph_eval
from scripts import phase27_review_set as builder


def case(**changes):
    return graph_eval.Case.model_validate({"id": "cross", "category": "related", "query": "跨论文比较",
        "evidence_ids": ["opaque-1", "opaque-2", "opaque-3"],
        "reasoning_type": "cross_paper_synthesis", "required_paper_ids": ["paper-a", "paper-b"], **changes})


def test_one_paper_or_partial_evidence_cannot_pass_cross_paper_completion():
    question = case()
    rows = [{"chunk_id": "opaque-1", "paper_id": "paper-a"},
            {"chunk_id": "opaque-2", "paper_id": "paper-a"},
            {"chunk_id": "opaque-3", "paper_id": "paper-b"}]
    partial = graph_eval.score_case(rows, question, 2)
    assert partial["recall"] == 2/3 and partial["paper_coverage_recall"] == .5
    assert partial["missing_paper_ids"] == ["paper-b"]
    assert not partial["all_required_papers_retrieved"] and not partial["complete_evidence"]
    both = graph_eval.score_case([rows[0], rows[2]], question, 2)
    assert both["all_required_papers_retrieved"] and not both["complete_evidence"]
    complete = graph_eval.score_case(rows, question, 3)
    assert complete["all_required_papers_retrieved"] and complete["complete_evidence"]


@pytest.mark.parametrize("changes", [
    {"required_paper_ids": ["paper-a"]}, {"required_paper_ids": ["paper-a", "paper-a"]},
    {"evidence_ids": ["one"]}, {"anchor_paper_id": "other"}, {"reasoning_type": "single_paper"},
])
def test_invalid_cross_paper_metadata_rejected(changes):
    with pytest.raises(ValidationError):
        case(**changes)


@pytest.mark.asyncio
async def test_multiple_chunk_ids_from_one_actual_paper_are_not_cross_paper_gold(monkeypatch):
    question = case()
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [
        ("opaque-1", "paper-a"), ("opaque-2", "paper-a"), ("opaque-3", "paper-a")])),
        scalars=AsyncMock(return_value=[]))
    @asynccontextmanager
    async def scope():
        yield session
    monkeypatch.setattr(graph_eval, "session_scope", scope)
    with pytest.raises(ValueError, match="declared required papers"):
        await graph_eval.validate_corpus(graph_eval.Dataset(corpus_snapshot="fixture", cases=[question]))


@pytest.mark.asyncio
async def test_cross_paper_labels_never_injected_into_query_only_retrieval(monkeypatch):
    rows = [{"chunk_id": "opaque-1", "paper_id": "paper-a"}]
    @asynccontextmanager
    async def scope():
        yield "db"
    hybrid = AsyncMock(return_value=rows)
    expand = AsyncMock(return_value=(rows + [{"chunk_id": "opaque-3", "paper_id": "paper-b"}], {"status": "ready"}))
    monkeypatch.setattr(graph_eval, "session_scope", scope)
    monkeypatch.setattr(graph_eval.vector_store, "hybrid_search", hybrid)
    monkeypatch.setattr(graph_eval, "expand_chunks", expand)
    monkeypatch.setattr(graph_eval, "wants_relations", lambda _: True)
    result = await graph_eval.evaluate_case(case(), "g", 4, use_anchor=False)
    hybrid.assert_awaited_once_with("db", "跨论文比较", 4)
    expand.assert_awaited_once_with("db", rows, 4, generation="g", query="跨论文比较")
    assert not result["baseline"]["all_required_papers_retrieved"]
    assert result["graph"]["all_required_papers_retrieved"]
    assert result["reasoning_type"] == "cross_paper_synthesis"


def test_cross_paper_summary_counts_failed_cases_in_completion_denominator():
    question = case()
    rows = [{"chunk_id": key, "paper_id": "paper-a" if i < 2 else "paper-b"}
            for i, key in enumerate(question.evidence_ids)]
    row = dict(id="one", category="related", reasoning_type="cross_paper_synthesis",
        baseline={**graph_eval.score_case(rows, question, 2), "elapsed_ms": 1},
        graph={**graph_eval.score_case(rows, question, 3), "elapsed_ms": 2, "incremental_ms": 1, "status": ["ready"]})
    failed = dict(id="two", category="related", reasoning_type="cross_paper_synthesis", error="TimeoutError")
    summary = graph_eval.summarize([row, failed])["multi_document"]
    assert summary["cases"] == 2 and summary["errors"] == 1
    assert summary["baseline_all_required_papers_retrieved_rate"] == 0
    assert summary["graph_all_required_papers_retrieved_rate"] == .5
    assert summary["graph_complete_evidence_rate"] == .5


def fixture_sources():
    pages = {key: ["" for _ in range(18)] for key in builder.SOURCES}
    for line in builder.SPECS.strip().splitlines():
        _, source, numbers, _, _, needle = line.split("|")
        for number in numbers.split(","):
            if int(number):
                pages[source][int(number)-1] += needle + " "
    for *_, locators in builder.CROSS_PAPER_SPECS:
        for source, page, needle in locators:
            pages[source][page-1] += needle + " "
    return {key: SimpleNamespace(chunks=text, file_hash=hashlib.sha256(key.encode()).hexdigest())
            for key, text in pages.items()}


def test_generator_adds_twelve_distinct_cases_and_preserves_original_sixty(monkeypatch):
    papers = fixture_sources()
    monkeypatch.setattr(builder, "load_paper", lambda root, key, *args: (papers[key], None))
    old, _ = builder.build(Path("."), include_cross_paper=False)
    dataset, review = builder.build(Path("."))
    assert dataset["cases"][:60] == old["cases"]
    assert len(dataset["cases"]) == 72 and len({c["query"] for c in dataset["cases"]}) == 72
    assert len(review["cases"]) == 72 and review["status"] == "pending" and not review["held_out"]
    assert review["dataset_sha256"] == hashlib.sha256(graph_eval.Dataset(**dataset).model_dump_json().encode()).hexdigest()
    cross = dataset["cases"][60:]
    assert {c["reasoning_type"] for c in cross} == set(graph_eval.MULTI_PAPER_TYPES)
    assert any(len(c["required_paper_ids"]) == 3 for c in cross)
    for item in cross:
        records = next(r for r in review["cases"] if r["case_id"] == item["id"])["sources"]
        assert {r["paper_id"] for r in records} == set(item["required_paper_ids"])
        assert all(r["source_excerpt"] and r["content_sha256"] for r in records)


def test_generator_rejects_missing_source_locator(monkeypatch):
    papers = fixture_sources()
    papers["regional"].chunks[0] = "unrelated text"
    monkeypatch.setattr(builder, "load_paper", lambda root, key, *args: (papers[key], None))
    with pytest.raises(ValueError, match="Missing source locator"):
        builder.build(Path("."))
