import os
from types import SimpleNamespace

os.environ.setdefault("OPENAI_API_KEY", "sk-test")

from app.models.paper import ParsedPaper, format_result_summary
from app.prompts.tag_extraction import (
    METHOD_CANDIDATE_USER_TEMPLATE,
    TAG_MERGE_USER_TEMPLATE,
)
from app.services.tag_extractor import (
    _build_tagset_from_merge,
    _call_openai,
    _extract_raw_keywords,
    _legacy_results,
    _merge_chunk_results,
    _normalize_candidate,
    _normalize_improvements,
    extract_tags,
)


def test_prompts_contain_candidate_and_merge_contracts() -> None:
    candidate_prompt = METHOD_CANDIDATE_USER_TEMPLATE.format(
        text="Attention is all you need."
    )
    merge_prompt = TAG_MERGE_USER_TEMPLATE.format(
        title="Attention Is All You Need",
        abstract="",
        raw_keywords="[]",
        candidates="[]",
    )

    assert "Attention is all you need." in candidate_prompt
    assert '"role": "proposed"' in candidate_prompt
    assert '"confidence": 0.0' in candidate_prompt
    assert '"result_summaries": ["Dataset | Metric | Value"]' in merge_prompt
    assert '"raw_keywords": ["string"]' in merge_prompt
    assert '"method_improvements"' in merge_prompt


def test_extract_raw_keywords_reads_keywords_and_index_terms() -> None:
    full_text = """\
Abstract
This paper studies efficient inference.
Keywords: NLP, LLM; efficient inference
1 Introduction
Language models are useful.
"""

    assert _extract_raw_keywords(full_text) == [
        "NLP",
        "LLM",
        "efficient inference",
    ]


def test_merge_chunk_results_dedup_and_canonicalize_preserving_order() -> None:
    chunks = [
        {
            "directions": ["NLP", "nlp", "Computer Vision"],
            "proposed_methods": ["Transformer", "transformer"],
            "compared_methods": ["LSTM"],
            "datasets": ["SQuAD", "squad"],
            "innovations": ["Uses self-attention", "Uses Self-Attention"],
            "results": [],
            "method_improvements": [],
        },
        {
            "directions": ["computer vision", "RL"],
            "proposed_methods": ["ResNet"],
            "compared_methods": [],
            "datasets": ["ImageNet"],
            "innovations": [],
            "results": [],
            "method_improvements": [],
        },
    ]

    tags = _merge_chunk_results(chunks)

    assert tags.directions == [
        "Natural Language Processing",
        "Computer Vision",
        "RL",
    ]
    assert tags.proposed_methods == ["Transformer", "ResNet"]
    assert tags.compared_methods == ["LSTM"]
    assert tags.datasets == ["SQuAD", "ImageNet"]
    assert tags.innovations == ["Uses self-attention"]


def test_merge_chunk_results_converts_legacy_results_to_summaries() -> None:
    chunks = [
        {
            "results": [
                {"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"},
                {"metric_name": "BLEU", "value": "27.5", "dataset": "WMT14"},
                {"metric_name": "BLEU", "value": "35.0", "dataset": "IWSLT"},
            ]
        }
    ]

    tags = _merge_chunk_results(chunks)

    assert tags.results == [
        {"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"},
        {"metric_name": "BLEU", "value": "27.5", "dataset": "WMT14"},
        {"metric_name": "BLEU", "value": "35.0", "dataset": "IWSLT"},
    ]
    assert tags.result_summaries == [
        "WMT14 | BLEU | 28.4",
        "WMT14 | BLEU | 27.5",
        "IWSLT | BLEU | 35.0",
    ]


def test_merge_chunk_results_ignores_malformed_entries() -> None:
    chunks = [
        {
            "directions": ["NLP", ""],
            "proposed_methods": [None, "Transformer"],
            "compared_methods": ["LSTM"],
            "datasets": ["SQuAD"],
            "innovations": ["Attention replaces recurrence"],
            "results": [
                "not-an-object",
                {"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"},
                {"metric_name": "BLEU"},
            ],
            "method_improvements": [
                "not-an-object",
                {
                    "improved_method": "Transformer",
                    "baseline_method": "LSTM",
                    "description": "Parallelizes sequence modeling",
                },
            ],
        }
    ]

    tags = _merge_chunk_results(chunks)

    assert tags.directions == ["Natural Language Processing"]
    assert tags.proposed_methods == ["Transformer"]
    assert tags.innovations == ["Attention replaces recurrence"]
    assert tags.results == [
        {"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"}
    ]
    assert tags.method_improvements == [
        {
            "improved_method": "Transformer",
            "baseline_method": "LSTM",
            "description": "Parallelizes sequence modeling",
        }
    ]


def test_build_tagset_from_merge_applies_hard_constraints() -> None:
    tags = _build_tagset_from_merge(
        {
            "directions": [
                "NLP",
                "Natural Language Processing",
                "LLM",
                "Inference Acceleration",
                "Computer Vision",
                "Robotics",
                "Speech",
            ],
            "proposed_methods": [
                "Transformer",
                "transformer",
                "BERT",
                "ResNet",
                "Extra Method",
            ],
            "compared_methods": ["LSTM", "GRU", "RNN"],
            "method_improvements": [
                {
                    "improved_method": "Transformer",
                    "baseline_method": "LSTM",
                    "description": "one",
                },
                {
                    "improved_method": "Transformer",
                    "baseline_method": "LSTM",
                    "description": "two",
                },
                {
                    "improved_method": "BERT",
                    "baseline_method": "LSTM",
                    "description": "three",
                },
            ],
            "result_summaries": ["WMT14 | BLEU | 28.4"],
        },
        raw_keywords=["NLP", "LLM"],
        candidates=[],
    )

    assert tags.directions == [
        "Natural Language Processing",
        "Large Language Models",
        "Efficient Inference",
        "Computer Vision",
        "Robotics",
    ]
    assert len(tags.proposed_methods) == 3
    assert len(tags.compared_methods) <= 1
    assert len(set(tags.proposed_methods + tags.compared_methods)) <= 4
    assert len(tags.method_improvements) <= 2
    assert tags.result_summaries == ["WMT14 | BLEU | 28.4"]
    assert tags.raw_keywords == ["NLP", "LLM"]


def test_build_tagset_from_merge_filters_generic_methods_from_both_paths() -> None:
    merged = _build_tagset_from_merge(
        {
            "proposed_methods": ["Deep Learning", "Transformer", "Model"],
            "compared_methods": ["Neural Network", "LSTM"],
        },
        raw_keywords=[],
        candidates=[],
    )
    fallback = _build_tagset_from_merge(
        {},
        raw_keywords=[],
        candidates=[
            {
                "name": "Machine Learning",
                "role": "proposed",
                "evidence": "generic",
                "confidence": 0.9,
            },
            {
                "name": "Artificial Intelligence",
                "role": "baseline",
                "evidence": "generic",
                "confidence": 0.9,
            },
        ],
    )

    assert merged.proposed_methods == ["Transformer"]
    assert merged.compared_methods == ["LSTM"]
    assert fallback.proposed_methods == []
    assert fallback.compared_methods == []


def test_nullable_candidate_and_improvement_fields_are_discarded() -> None:
    assert _normalize_candidate({"name": None, "role": "proposed"}) is None
    assert _normalize_candidate({"name": "Transformer", "role": None}) is None
    assert (
        _normalize_candidate({"name": "Deep Learning", "role": "proposed"})
        is None
    )
    assert _normalize_candidate(
        {
            "name": "Transformer",
            "role": "proposed",
            "evidence": None,
            "confidence": 0.9,
        }
    ) == {
        "name": "Transformer",
        "role": "proposed",
        "evidence": "",
        "confidence": 0.9,
    }
    assert _normalize_improvements(
        [
            {
                "improved_method": None,
                "baseline_method": "LSTM",
                "description": "invalid",
            },
            {
                "improved_method": "BERT",
                "baseline_method": None,
                "description": "invalid",
            },
        ]
    ) == []


def test_nullable_result_fields_do_not_create_pseudo_results() -> None:
    payload = {
        "results": [
            {"metric_name": None, "value": "28.4", "dataset": "WMT14"},
            {"metric_name": "BLEU", "value": None, "dataset": "WMT14"},
            {"metric_name": "BLEU", "value": 28.4, "dataset": "WMT14"},
        ]
    }

    assert _legacy_results(payload) == []
    assert format_result_summary(
        {"dataset": None, "metric_name": None, "value": None}
    ) == ""


def test_call_openai_returns_parsed_json() -> None:
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content='{"candidates": [{"name": "Transformer"}]}'
                )
            )
        ]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_: response)
        )
    )

    result = _call_openai(client, "some text")

    assert result == {"candidates": [{"name": "Transformer"}]}


def test_call_openai_returns_none_on_client_error() -> None:
    def fail(_: object, **kwargs: object) -> object:
        raise RuntimeError("API down")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fail))
    )

    assert _call_openai(client, "some text") is None


def test_extract_tags_runs_candidate_then_fulltext_merge(monkeypatch) -> None:
    paper = ParsedPaper(
        paper_id="1706.03762",
        title="Attention Is All You Need",
        authors=[],
        filename="1706.03762.pdf",
        abstract="We propose the Transformer.",
        full_text="Keywords: NLP, LLM\nWe propose Transformer.",
        chunks=["We propose Transformer."],
    )
    calls: list[str] = []

    monkeypatch.setattr(
        "app.services.tag_extractor._build_openai_client",
        lambda: object(),
    )

    def fake_candidate_call(client, text, **kwargs):
        calls.append("candidate")
        return {
            "candidates": [
                {
                    "name": "Transformer",
                    "role": "proposed",
                    "evidence": text,
                    "confidence": 0.95,
                },
                {
                    "name": "LSTM",
                    "role": "baseline",
                    "evidence": "baseline",
                    "confidence": 0.8,
                },
            ]
        }

    def fake_merge_call(client, system_prompt, user_prompt):
        calls.append("merge")
        assert "Attention Is All You Need" in user_prompt
        assert '"NLP"' in user_prompt
        assert '"Transformer"' in user_prompt
        return {
            "directions": ["NLP", "LLM"],
            "proposed_methods": ["Transformer"],
            "compared_methods": ["LSTM"],
            "method_improvements": [
                {
                    "improved_method": "Transformer",
                    "baseline_method": "LSTM",
                    "description": "parallel attention",
                }
            ],
            "datasets": ["WMT14"],
            "innovations": ["self-attention"],
            "result_summaries": ["WMT14 | BLEU | 28.4"],
            "raw_keywords": ["NLP", "LLM"],
        }

    monkeypatch.setattr(
        "app.services.tag_extractor._call_openai",
        fake_candidate_call,
    )
    monkeypatch.setattr(
        "app.services.tag_extractor._call_openai_prompt",
        fake_merge_call,
    )

    tags = extract_tags(paper)

    assert calls == ["candidate", "merge"]
    assert tags.directions == [
        "Natural Language Processing",
        "Large Language Models",
    ]
    assert tags.proposed_methods == ["Transformer"]
    assert tags.compared_methods == ["LSTM"]
    assert tags.result_summaries == ["WMT14 | BLEU | 28.4"]


def test_extract_tags_uses_safe_fallback_when_merge_fails(monkeypatch) -> None:
    paper = ParsedPaper(
        paper_id="p1",
        title="A Method",
        authors=[],
        filename="p1.pdf",
        full_text="Keywords: efficient inference",
        chunks=["We propose FastNet and compare with SlowNet."],
    )
    monkeypatch.setattr(
        "app.services.tag_extractor._build_openai_client",
        lambda: object(),
    )
    monkeypatch.setattr(
        "app.services.tag_extractor._call_openai",
        lambda client, text, **kwargs: {
            "candidates": [
                {
                    "name": "FastNet",
                    "role": "proposed",
                    "evidence": text,
                    "confidence": 0.9,
                },
                {
                    "name": "SlowNet",
                    "role": "baseline",
                    "evidence": text,
                    "confidence": 0.8,
                },
            ]
        },
    )
    monkeypatch.setattr(
        "app.services.tag_extractor._call_openai_prompt",
        lambda client, system_prompt, user_prompt: None,
    )

    tags = extract_tags(paper)

    assert tags.directions == ["Efficient Inference"]
    assert tags.proposed_methods == ["FastNet"]
    assert tags.compared_methods == ["SlowNet"]


def test_extract_tags_with_empty_text_returns_empty_tags() -> None:
    paper = ParsedPaper(
        paper_id="p1",
        title="Empty Paper",
        authors=[],
        filename="empty.pdf",
        full_text="",
        chunks=[],
    )

    tags = extract_tags(paper)

    assert tags.directions == []
    assert tags.proposed_methods == []
    assert tags.result_summaries == []
