from app.services.entity_canonicalization import (
    canonicalize_direction,
    canonicalize_method,
    deduplicate_names,
)


def test_direction_aliases_are_canonicalized() -> None:
    assert canonicalize_direction("NLP") == "Natural Language Processing"
    assert (
        canonicalize_direction("Natural Language Processing")
        == "Natural Language Processing"
    )
    assert canonicalize_direction("LLM") == "Large Language Models"
    assert (
        canonicalize_direction("Inference Acceleration")
        == "Efficient Inference"
    )


def test_method_aliases_and_case_are_canonicalized() -> None:
    assert canonicalize_method(" transformer ") == "Transformer"
    assert canonicalize_method("TRANSFORMERS") == "Transformer"
    assert canonicalize_method("ResNet") == "ResNet"


def test_generic_method_terms_are_filtered_deterministically() -> None:
    generic_terms = [
        "Deep Learning",
        "neural networks",
        "Neural  Network",
        "model",
        "MODELS",
        "machine learning",
        "artificial intelligence",
        "AI",
        "ML",
    ]

    assert [canonicalize_method(term) for term in generic_terms] == [
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
    ]
    assert canonicalize_method(None) == ""


def test_deduplicate_names_is_deterministic_and_preserves_order() -> None:
    values = ["NLP", "Natural Language Processing", "llm", "LLM"]

    assert deduplicate_names(values, "direction") == [
        "Natural Language Processing",
        "Large Language Models",
    ]
