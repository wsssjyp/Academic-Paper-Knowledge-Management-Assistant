from types import SimpleNamespace

import pytest

from app.models.paper import ParsedPaper
from app.models.research import ResearchEntity, SourceSpan
from app.services.graph_lineage import _join_paths, verified_claims
from app.services.research_records import align_source_quote, bind_span, resolve_entity, supports_relation
from app.services.tag_extractor import extract_tags


def source(content, index=0, revision="r1"):
    return SimpleNamespace(paper_id="paper", chunk_id=f"chunk{index}", chunk_index=index,
                           content=content, metadata_json={"parsing_revision": revision})


def relation(predicate="BASED_ON", quote="FastBERT is based on BERT for text classification."):
    return dict(predicate=predicate, subject=dict(name="FastBERT", mention="FastBERT"),
                object=dict(name="BERT", mention="BERT"),
                evidence=dict(quote=quote, chunk_index=0))


@pytest.mark.parametrize("predicate,quote", [
    ("BASED_ON", "FastBERT is based on BERT for text classification."),
    ("USES_COMPONENT", "FastBERT uses BERT as its encoder component."),
    ("ADAPTS", "FastBERT adapts BERT for efficient classification."),
    ("IMPROVES_ON", "FastBERT improves on BERT on the reported task."),
    ("COMPARES_WITH", "FastBERT compares with BERT on the same task."),
])
def test_typed_relations_keep_predicate_and_current_source(predicate, quote):
    chunk = source(quote)
    raw = relation(predicate, quote)
    raw["evidence"] = bind_span(SourceSpan.model_validate(raw["evidence"]), [chunk], "paper").model_dump()
    paper = SimpleNamespace(paper_id="paper", research_relations=[raw], method_improvements=[])
    claim = next(iter(verified_claims(paper, [chunk]).values()))
    assert claim["predicate"] == predicate
    assert claim["subject_entity_id"] != claim["object_entity_id"]
    assert not verified_claims(paper, [source(quote, revision="r2")])
    assert not verified_claims(paper, [source(quote + " source changed")])


def test_relation_guard_rejects_wrong_direction_negation_and_comparison_as_improvement():
    assert not supports_relation("BASED_ON", "BERT", "FastBERT", "FastBERT is based on BERT.")
    assert not supports_relation("IMPROVES_ON", "FastBERT", "BERT", "FastBERT does not improve BERT.")
    assert not supports_relation("IMPROVES_ON", "FastBERT", "BERT", "FastBERT compares with BERT.")


def test_alias_requires_explicit_definition_and_versions_remain_distinct():
    definition = source("Novel Image Language Encoder (NILE) is a foundation model.")
    entity = ResearchEntity(name="Novel Image Language Encoder", mention="NILE", aliases=["NILE"])
    assert resolve_entity(entity, [definition], "paper") is None
    entity.alias_evidence = bind_span(SourceSpan(quote=definition.content, chunk_index=0), [definition], "paper")
    resolved = resolve_entity(entity, [definition], "paper")
    assert "nile" in resolved["aliases"]
    long_name = ResearchEntity(name=entity.name, mention=entity.name)
    assert resolve_entity(long_name, [], "other")["entity_id"] == resolved["entity_id"]
    definition.content = "Novel Image Language Encoder and NILE are mentioned together."
    assert resolve_entity(entity, [definition], "paper") is None
    v1 = resolve_entity(ResearchEntity(name="CLIP ViT-B/16", mention="CLIP ViT-B/16"), [], "paper")
    v2 = resolve_entity(ResearchEntity(name="CLIP ViT-L/14", mention="CLIP ViT-L/14"), [], "paper")
    assert v1["entity_id"] != v2["entity_id"]


def test_unresolved_acronym_is_paper_scoped_and_curated_names_are_shared():
    sam = ResearchEntity(name="SAM", mention="SAM")
    assert resolve_entity(sam, [], "segmentation")["entity_id"] != resolve_entity(sam, [], "optimization")["entity_id"]
    lower = ResearchEntity(name="sam", mention="SAM")
    assert resolve_entity(lower, [], "segmentation")["entity_id"] == resolve_entity(sam, [], "segmentation")["entity_id"]
    bert = ResearchEntity(name="BERT", mention="BERT")
    assert resolve_entity(bert, [], "a")["entity_id"] == resolve_entity(bert, [], "b")["entity_id"]


@pytest.mark.parametrize("predicate,verb", [("ADAPTS", "adapted"), ("ADAPTS", "modified"),
                                          ("USES_COMPONENT", "used"), ("IMPROVES_ON", "improved on"),
                                          ("COMPARES_WITH", "compared with")])
def test_paper_past_tense_keeps_same_relation_semantics(predicate, verb):
    assert supports_relation(predicate, "MaskCLIP", "CLIP", f"MaskCLIP first {verb} the architecture of CLIP for segmentation.")


def test_unproven_extra_alias_cannot_poison_an_exact_source_mention():
    entity = ResearchEntity(name="MaskCLIP", mention="MaskCLIP", aliases=["Unproven Alias"])
    resolved = resolve_entity(entity, [], "paper")
    assert resolved and resolved["aliases"] == ["maskclip"]


def test_pdf_word_wrap_alignment_restores_exact_source_without_rewriting_numbers():
    actual = "MaskCLIP first adapted the visual trans- former architecture of CLIP for segmentation."
    model = actual.replace("trans- former", "transformer")
    bound = bind_span(SourceSpan(quote=model, chunk_index=0), [source(actual)], "paper")
    assert bound.quote == actual
    assert bound.quote in actual
    assert supports_relation("ADAPTS", "MaskCLIP", "CLIP", bound.quote)
    assert align_source_quote("zero-shot recognition", "zero- shot recognition") == "zero- shot recognition"
    assert align_source_quote("Model A reports 95.2 points.", "Model A reports -95.2 points.") is None
    assert align_source_quote("Model A reports 95 points.", "Model A reports 95.2 points.") is None
    assert align_source_quote("We resign the agreement.", "We re-sign the agreement.") is None
    assert align_source_quote("A transformer encoder", "A trans- former encoder; A trans-\nformer encoder") is None
    from app.services.tag_extractor import _extract_relations
    records = _extract_relations({"research_relations": [{
        "predicate": "ADAPTS", "subject": {"name": "MaskCLIP", "mention": "MaskCLIP"},
        "object": {"name": "CLIP", "mention": "CLIP"},
        "evidence": {"quote": model, "chunk_index": 0},
    }]}, [source(actual)], "paper")
    assert len(records) == 1 and records[0].evidence.quote == actual


def test_extraction_keeps_relations_when_tag_merge_fails_and_exceeds_display_limit(monkeypatch):
    quotes = [f"NewMethod{i} is based on BERT for the classification task." for i in range(5)]
    paper = ParsedPaper(paper_id="paper", title="Relations", filename="p.pdf", chunks=quotes)
    monkeypatch.setattr("app.services.tag_extractor._build_openai_client", lambda: object())
    def extract(client, text):
        index = next(i for i, quote in enumerate(quotes) if f"[chunk_index={i}]\n{quote}" in text)
        # Return all visible source records, as overlapping context can do.
        records = []
        for i, quote in enumerate(quotes):
            if f"[chunk_index={i}]" in text:
                raw = relation(quote=quote)
                raw["subject"] = dict(name=f"NewMethod{i}", mention=f"NewMethod{i}")
                raw["evidence"]["chunk_index"] = i
                records.append(raw)
        return {"research_relations": records}
    monkeypatch.setattr("app.services.tag_extractor._call_openai", extract)
    monkeypatch.setattr("app.services.tag_extractor._call_openai_prompt", lambda *args: None)
    tags = extract_tags(paper)
    assert len(tags.research_relations) == 5
    assert all(record.evidence.content_hash for record in tags.research_relations)


def test_paths_do_not_chain_comparison_or_mismatched_entity_ids():
    first = dict(id="a", paper_id="a", subject="new", baseline="middle", predicate="BASED_ON",
                 subject_entity_id="new", object_entity_id="middle-v1")
    second = dict(id="b", paper_id="b", subject="middle", baseline="old", predicate="ADAPTS",
                  subject_entity_id="middle-v2", object_entity_id="old")
    assert not _join_paths([first], [second])
    second["subject_entity_id"] = "middle-v1"
    path = _join_paths([first], [second])[0]
    assert path["predicates"] == ["BASED_ON", "ADAPTS"]
    assert path["implies_transitive_superiority"] is False
    second["predicate"] = "COMPARES_WITH"
    assert not _join_paths([first], [second])
    second["predicate"] = "ADAPTS"
    second["subject"] = "an explicitly defined alias"
    assert len(_join_paths([first], [second])) == 1
