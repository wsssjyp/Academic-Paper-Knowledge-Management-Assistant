import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from app.models.paper import TagSet
from app.models.research import ResearchRelation
from app.services.graph_lineage import verified_claims
from scripts.phase27_quality_pilot import remap_sample_evidence


@pytest.mark.asyncio
async def test_pilot_records_raw_attempt_and_repairs_against_only_visible_ids():
    from scripts.phase27_quality_pilot import answer
    def response(value):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value), finish_reason="stop")],
            usage=SimpleNamespace(completion_tokens=10, prompt_tokens=20), model="fixture")
    create = AsyncMock(side_effect=[response('{"summary":"result [p06]"}'),
        response('{"summary":"result [regional:p06]","citations":[{"evidence_id":"regional:p06"}]}')])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = await answer(client, "question", ["regional:p06"], {"regional:p06": "source"})
    assert result["reference_valid"] and result["corrections"] == 1
    assert result["completion_tokens"] == 20
    assert [a["reference_valid"] for a in result["attempts"]] == [False, True]
    assert result["attempts"][0]["raw_answer"] == '{"summary":"result [p06]"}'


def test_sampled_page_evidence_resolves_only_after_remapping_to_original_source():
    quote = "FastBERT is based on BERT for classification."
    tags = TagSet(research_relations=[ResearchRelation.model_validate({
        "predicate": "BASED_ON", "subject": {"name": "FastBERT", "mention": "FastBERT"},
        "object": {"name": "BERT", "mention": "BERT"},
        "evidence": {"quote": quote, "chunk_index": 1,
                     "content_hash": hashlib.sha256(quote.encode()).hexdigest()},
    })])
    chunks = [SimpleNamespace(paper_id="p", chunk_id=f"p:{i}", chunk_index=i,
                              content=quote if i == 6 else "Unrelated source page.", metadata_json={})
              for i in range(8)]
    paper = SimpleNamespace(paper_id="p", research_relations=[row.model_dump() for row in tags.research_relations],
                            method_improvements=[])
    assert not verified_claims(paper, chunks)
    remap_sample_evidence(tags, (4, 7))
    paper.research_relations = [row.model_dump() for row in tags.research_relations]
    assert next(iter(verified_claims(paper, chunks).values()))["chunk_id"] == "p:6"
