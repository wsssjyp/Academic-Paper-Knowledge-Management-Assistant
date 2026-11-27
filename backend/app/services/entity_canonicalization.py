"""Deterministic canonicalization for graph entity names."""

from __future__ import annotations

import re

_DIRECTION_ALIASES = {
    "nlp": "Natural Language Processing",
    "natural language processing": "Natural Language Processing",
    "natural language processing nlp": "Natural Language Processing",
    "llm": "Large Language Models",
    "llms": "Large Language Models",
    "large language model": "Large Language Models",
    "large language models": "Large Language Models",
    "inference acceleration": "Efficient Inference",
    "efficient inference": "Efficient Inference",
}

_METHOD_ALIASES = {
    "transformer": "Transformer",
    "transformers": "Transformer",
    "bert": "BERT",
    "resnet": "ResNet",
    "llama": "LLaMA",
    "clip": "CLIP",
    "contrastive language image pretraining": "CLIP",
    "contrastive language image pre training": "CLIP",
}

_GENERIC_METHOD_KEYS = {
    "ai",
    "ai ml",
    "artificial intelligence",
    "deep learning",
    "machine learning",
    "ml",
    "model",
    "models",
    "neural network",
    "neural networks",
}


def _normalize_key(value: str) -> str:
    """Normalize an entity name for deterministic alias lookup."""
    normalized = value.strip().lower()
    normalized = re.sub(r"[\s_]+", " ", normalized)
    normalized = re.sub(r"\s*\(([^()]*)\)\s*$", r" \1", normalized)
    normalized = normalized.replace("-", " ")
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _display_name(value: str) -> str:
    """Return a stable display name while preserving meaningful casing."""
    return re.sub(r"\s+", " ", value.strip())


def canonicalize_direction(value: str) -> str:
    """Canonicalize a research direction name."""
    if not isinstance(value, str):
        return ""
    key = _normalize_key(value)
    if not key:
        return ""
    return _DIRECTION_ALIASES.get(key, _display_name(value))


def canonicalize_method(value: str) -> str:
    """Canonicalize a method name."""
    if not isinstance(value, str):
        return ""
    key = _normalize_key(value)
    if not key or key in _GENERIC_METHOD_KEYS:
        return ""
    return _METHOD_ALIASES.get(key, _display_name(value))


def deduplicate_names(
    values: list[str],
    kind: str,
    limit: int | None = None,
) -> list[str]:
    """Canonicalize and de-duplicate names while preserving input order."""
    canonicalizer = _canonicalizer_for(kind)
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        name = canonicalizer(value)
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        output.append(name)
        if limit is not None and len(output) >= limit:
            break
    return output


def deduplicate_strings(
    values: list[str],
    limit: int | None = None,
) -> list[str]:
    """De-duplicate free-form strings without changing their casing."""
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        name = re.sub(r"\s+", " ", value.strip())
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        output.append(name)
        if limit is not None and len(output) >= limit:
            break
    return output


def _canonicalizer_for(kind: str):
    if kind == "direction":
        return canonicalize_direction
    if kind == "method":
        return canonicalize_method
    raise ValueError(f"Unsupported entity kind: {kind}")
