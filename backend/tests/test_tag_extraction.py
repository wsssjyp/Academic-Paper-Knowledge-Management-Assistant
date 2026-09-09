import os
from types import SimpleNamespace

os.environ.setdefault("OPENAI_API_KEY", "sk-test")

from app.models.paper import ParsedPaper
from app.prompts.tag_extraction import TAG_EXTRACTION_USER_TEMPLATE
from app.services.tag_extractor import _call_openai, _merge_chunk_results, extract_tags


def test_prompt_format_contains_paper_text_and_json_schema() -> None:
    prompt = TAG_EXTRACTION_USER_TEMPLATE.format(text="Attention is all you need.")

    assert "Attention is all you need." in prompt
    assert '"directions": ["string"]' in prompt
    assert '"method_improvements"' in prompt


def test_merge_chunk_results_dedup_preserving_order() -> None:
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

    assert tags.directions == ["NLP", "Computer Vision", "RL"]
    assert tags.proposed_methods == ["Transformer", "ResNet"]
    assert tags.compared_methods == ["LSTM"]
    assert tags.datasets == ["SQuAD", "ImageNet"]
    assert tags.innovations == ["Uses self-attention"]


def test_merge_chunk_results_dedup_results_by_metric_and_dataset() -> None:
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

    assert len(tags.results) == 2
    assert tags.results[0]["value"] == "28.4"
    assert tags.results[1]["dataset"] == "IWSLT"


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

    assert tags.directions == ["NLP"]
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


def test_call_openai_returns_parsed_json() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"directions": ["NLP"]}'))]
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: response)))

    result = _call_openai(client, "some text")

    assert result == {"directions": ["NLP"]}


def test_call_openai_returns_none_on_client_error() -> None:
    def fail(_: object, **kwargs: object) -> object:
        raise RuntimeError("API down")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fail)))

    assert _call_openai(client, "some text") is None


def test_extract_tags_with_empty_chunks_returns_empty_tags() -> None:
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
    assert tags.results == []
