from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.maintenance import research_extract
from app.models.paper import TagSet
from app.models.research import ResearchRelation


def fixture():
    paper = SimpleNamespace(paper_id="p", filename="p.pdf", title="Paper", abstract="",
                            research_relations=[], experiments=[], datasets=[])
    chunk = SimpleNamespace(chunk_id="c", chunk_index=0, content="NewMethod is based on BERT for classification.",
                            metadata_json={"parsing_revision": "r1"})
    return paper, [chunk]


@pytest.mark.asyncio
async def test_preview_never_calls_model_or_schedules_writes(monkeypatch):
    session = AsyncMock()
    @asynccontextmanager
    async def scope():
        yield session
    monkeypatch.setattr(research_extract, "session_scope", scope)
    monkeypatch.setattr(research_extract, "read_source", AsyncMock(return_value=fixture()))
    model = Mock()
    monkeypatch.setattr(research_extract, "extract_tags", model)
    result = await research_extract.enrich("p")
    assert result["applied"] is False
    model.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_source_rejects_model_results_without_holding_lock_during_model(monkeypatch):
    paper, chunks = fixture()
    locked = False
    @asynccontextmanager
    async def scope():
        yield AsyncMock()
    @asynccontextmanager
    async def lock(paper_id):
        nonlocal locked
        locked = True
        try:
            yield
        finally:
            locked = False
    def model(parsed):
        assert not locked
        chunks[0].metadata_json["parsing_revision"] = "r2"
        return TagSet(research_relations=[ResearchRelation.model_validate({
            "predicate": "BASED_ON", "subject": {"name": "NewMethod", "mention": "NewMethod"},
            "object": {"name": "BERT", "mention": "BERT"},
            "evidence": {"quote": parsed.chunks[0], "chunk_index": 0},
        })])
    monkeypatch.setattr(research_extract, "session_scope", scope)
    monkeypatch.setattr(research_extract, "paper_claim", lock)
    monkeypatch.setattr(research_extract, "read_source", AsyncMock(return_value=(paper, chunks)))
    monkeypatch.setattr(research_extract, "extract_tags", model)
    enqueue = AsyncMock()
    monkeypatch.setattr(research_extract, "record_paper_change", enqueue)
    with pytest.raises(ValueError, match="source changed"):
        await research_extract.enrich("p", apply=True)
    enqueue.assert_not_awaited()
    assert paper.research_relations == []


def test_enrichment_preserves_conflicts_and_does_not_silently_truncate():
    assert research_extract.merge_records([{"claim": "old"}], [{"claim": "new"}], 2) == [
        {"claim": "old"}, {"claim": "new"},
    ]
    with pytest.raises(ValueError, match="budget exceeded"):
        research_extract.merge_records([{"claim": "old"}], [{"claim": "new"}], 1)


@pytest.mark.asyncio
async def test_repeating_current_evidence_does_not_enqueue_projection(monkeypatch):
    paper, chunks = fixture()
    relation = ResearchRelation.model_validate({
        "predicate": "BASED_ON", "subject": {"name": "NewMethod", "mention": "NewMethod"},
        "object": {"name": "BERT", "mention": "BERT"},
        "evidence": {"quote": chunks[0].content, "chunk_index": 0},
    })
    paper.research_relations = [relation.model_dump()]
    session = AsyncMock()
    @asynccontextmanager
    async def scope(*args):
        yield session
    monkeypatch.setattr(research_extract, "session_scope", scope)
    monkeypatch.setattr(research_extract, "paper_claim", scope)
    monkeypatch.setattr(research_extract, "read_source", AsyncMock(return_value=(paper, chunks)))
    monkeypatch.setattr(research_extract, "extract_tags", Mock(return_value=TagSet(research_relations=[relation])))
    enqueue = AsyncMock()
    monkeypatch.setattr(research_extract, "record_paper_change", enqueue)
    result = await research_extract.enrich("p", apply=True)
    assert result["status"] == "already_current"
    enqueue.assert_not_awaited()
    session.flush.assert_not_awaited()
