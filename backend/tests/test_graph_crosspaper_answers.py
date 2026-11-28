"""Visible-context boundaries and paired answer source attribution."""
import hashlib
from unittest.mock import AsyncMock

import pytest

from app.maintenance.graph_eval import Dataset
from scripts.phase27_quality_pilot import answer_context
from scripts import phase27_crosspaper_answers as runner
from test_graph_crosspaper_eval import case


@pytest.mark.parametrize("unknown", ["[p02]", "[survey:p99]", "[[survey:p02]]", "[survey:p02】", "[ survey:p02 ]"])
def test_citation_normalization_does_not_guess_or_strip_multiple_layers(unknown):
    from app.agent.runtime.references import ReferenceValidationError, normalize_references

    with pytest.raises(ReferenceValidationError):
        normalize_references({"citations": [{"evidence_id": unknown}]}, {"survey:p02"})


def test_context_never_advertises_a_header_without_source_text():
    context = answer_context(["opaque-a", "opaque-b"], {"opaque-a": "abc", "opaque-b": "def"},
                             context_chars=len("[opaque-a] abc\n\n[opaque-b] "))
    assert context["available_evidence_ids"] == ["opaque-a"]
    assert context["text"] == "[opaque-a] abc"
    assert len(context["text"]) <= context["char_budget"]


def test_context_records_actual_truncation_and_preserves_retrieval_order():
    context = answer_context(["b", "a", "b"], {"a": "alpha", "b": "beta"}, context_chars=100, per_chunk_chars=3)
    assert context["text"] == "[b] bet\n\n[a] alp"
    assert all(source["truncated"] for source in context["sources"])
    assert context["sources"][0]["visible_sha256"] == hashlib.sha256(b"bet").hexdigest()


def test_citation_paper_coverage_requires_both_actual_source_owners():
    question = case()
    result = {"citations": [{"evidence_id": "opaque-1"}, {"evidence_id": "opaque-2"}]}
    coverage = runner.citation_coverage(result, question,
        {"opaque-1": "paper-a", "opaque-2": "paper-a", "opaque-3": "paper-b"})
    assert coverage["missing_cited_paper_ids"] == ["paper-b"]
    assert not coverage["all_required_papers_cited"]
    assert coverage["gold_evidence_citation_recall"] == 2/3


@pytest.mark.asyncio
async def test_answer_harness_rejects_mismatched_data_before_provider_or_database(monkeypatch, tmp_path):
    verify = AsyncMock()
    monkeypatch.setattr(runner, "verify_review_sources", verify)
    with pytest.raises(ValueError, match="fingerprints"):
        await runner.run(Dataset(corpus_snapshot="fixture", cases=[case()]),
            {"dataset_sha256": "different"}, {}, tmp_path / "report.json")
    verify.assert_not_awaited()
