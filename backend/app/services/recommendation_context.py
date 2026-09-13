"""Shared retrieval context assembly for recommendation workflows."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from app.config import settings
from app.models.recommendation import RecommendationSource
from app.services.graph_store import graph_store
from app.services.vector_store import vector_store

logger = logging.getLogger(__name__)

ABSTRACT_CHAR_LIMIT = 1200
MAX_RESULT_SUMMARIES = 3
MAX_INNOVATIONS = 2
TAG_LIST_FIELDS = (
    "directions",
    "proposed_methods",
    "compared_methods",
    "datasets",
    "result_summaries",
    "innovations",
    "raw_keywords",
)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            output.append(item.strip())
    return output


def _normalize_tags(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, Mapping):
        return {field: [] for field in TAG_LIST_FIELDS}
    return {
        field: _string_list(value.get(field))
        for field in TAG_LIST_FIELDS
    }


def _merge_tags(*values: Any) -> dict[str, list[str]]:
    output = {field: [] for field in TAG_LIST_FIELDS}
    seen = {field: set() for field in TAG_LIST_FIELDS}
    for raw_value in values:
        normalized = _normalize_tags(raw_value)
        for field in TAG_LIST_FIELDS:
            for item in normalized[field]:
                key = item.casefold()
                if key in seen[field]:
                    continue
                seen[field].add(key)
                output[field].append(item)
    return output


def _tags_have_values(tags: Mapping[str, Any]) -> bool:
    return any(_string_list(tags.get(field)) for field in TAG_LIST_FIELDS)


def _result_tags(result: Mapping[str, Any]) -> dict[str, list[str]]:
    return _normalize_tags(result.get("tags"))


def _context_tags(context: Mapping[str, Any]) -> dict[str, list[str]]:
    paper = context.get("paper")
    paper_tags = paper.get("tags") if isinstance(paper, Mapping) else None
    tags = _merge_tags(
        context.get("tags"),
        paper_tags,
    )
    if isinstance(paper, Mapping):
        tags = _merge_tags(tags, paper)
    return tags


def _limit_tags(tags: Mapping[str, Any]) -> dict[str, list[str]]:
    normalized = _normalize_tags(tags)
    normalized["result_summaries"] = normalized["result_summaries"][
        :MAX_RESULT_SUMMARIES
    ]
    normalized["innovations"] = normalized["innovations"][:MAX_INNOVATIONS]
    return normalized


def _source_to_payload(source: RecommendationSource) -> dict[str, Any]:
    return source.model_dump(mode="json")


def _sources_json(sources: Iterable[RecommendationSource]) -> str:
    return json.dumps(
        [_source_to_payload(source) for source in sources],
        ensure_ascii=False,
        sort_keys=True,
    )


def _fit_tail_sources(
    sources: list[RecommendationSource],
    budget: int,
) -> list[RecommendationSource]:
    while len(sources) > 1 and len(_sources_json(sources)) > budget:
        sources.pop()
    return sources


def _fit_single_source(
    source: RecommendationSource,
    budget: int,
) -> RecommendationSource:
    """Trim one source while keeping its paper identity whenever possible."""
    if len(_sources_json([source])) <= budget:
        return source

    context = dict(source.context or {})
    retrieval_context = dict(source.retrieval_context or {})

    # Remove graph detail before removing the source itself.
    context["edges"] = []
    context["nodes"] = []
    source.context = context
    if len(_sources_json([source])) <= budget:
        return source

    # Tags are useful but can be reduced field by field.
    tags = dict(retrieval_context.get("tags") or {})
    trim_order = (
        "raw_keywords",
        "innovations",
        "compared_methods",
        "result_summaries",
        "datasets",
        "proposed_methods",
        "directions",
    )
    for field in trim_order:
        if tags.get(field):
            tags[field] = []
            retrieval_context["tags"] = tags
            context["tags"] = tags if _tags_have_values(tags) else {}
            source.retrieval_context = retrieval_context
            source.context = context
            if len(_sources_json([source])) <= budget:
                return source

    # Shorten duplicated abstracts while preserving the source identity.
    abstract = source.abstract
    while abstract and len(_sources_json([source])) > budget:
        excess = len(_sources_json([source])) - budget
        new_length = max(0, len(abstract) - max(1, excess))
        abstract = abstract[:new_length]
        source.abstract = abstract
        paper = context.get("paper")
        if isinstance(paper, Mapping):
            paper = dict(paper)
            paper["abstract"] = abstract
            context["paper"] = paper
        retrieval_context["abstract"] = abstract
        source.context = context
        source.retrieval_context = retrieval_context

    return source


def fit_sources_to_budget(
    sources: list[RecommendationSource],
    budget: int | None = None,
) -> list[RecommendationSource]:
    """Keep the best-ranked source prefixes within the context budget."""
    if not sources:
        return []
    limit = (
        settings.recommendation_context_char_budget
        if budget is None
        else budget
    )
    ordered = sorted(sources, key=lambda source: source.rank or 10**9)
    ordered = _fit_tail_sources(ordered, limit)
    if ordered:
        _fit_single_source(ordered[0], limit)
    return ordered


async def retrieve_sources(query: str, top_k: int) -> list[RecommendationSource]:
    """Retrieve Qdrant sources and attach Neo4j context when available."""
    retrieved = vector_store.hybrid_search(query, k=top_k)
    if not retrieved:
        return []

    sources: list[RecommendationSource] = []
    for result in retrieved:
        paper_id = str(result.get("paper_id") or "").strip()
        if not paper_id:
            continue

        title = str(result.get("title") or "")
        abstract = str(result.get("abstract") or "")[:ABSTRACT_CHAR_LIMIT]
        qdrant_tags = _limit_tags(_result_tags(result))
        graph_context: dict[str, Any] | None = None
        graph_available = False
        try:
            candidate = await graph_store.get_research_context(paper_id)
            if isinstance(candidate, Mapping) and candidate.get("paper") is not None:
                graph_context = dict(candidate)
                graph_available = True
        except Exception as exc:
            logger.warning(
                "Graph context unavailable for paper %s: %s",
                paper_id,
                exc,
            )

        if graph_available and graph_context is not None:
            graph_paper = graph_context.get("paper")
            if isinstance(graph_paper, Mapping):
                title = str(graph_paper.get("title") or title)
                graph_abstract = str(graph_paper.get("abstract") or "")
                if not abstract:
                    abstract = graph_abstract[:ABSTRACT_CHAR_LIMIT]
            graph_tags = _context_tags(graph_context)
            tags = _limit_tags(_merge_tags(qdrant_tags, graph_tags))
            context = dict(graph_context)
            if _tags_have_values(tags):
                context["tags"] = tags
        else:
            tags = qdrant_tags
            context = {
                "paper": {
                    "paper_id": paper_id,
                    "title": title,
                    "abstract": abstract,
                },
                "edges": [],
                "nodes": [],
            }
            if _tags_have_values(tags):
                context["tags"] = tags
            graph_context = context

        retrieval_context: dict[str, Any] = {
            "source": "qdrant",
            "title": title,
            "abstract": abstract,
            "tags": tags,
        }
        sources.append(
            RecommendationSource(
                paper_id=paper_id,
                title=title,
                abstract=abstract,
                rank=int(result.get("rank") or 0),
                score=float(result.get("score") or 0.0),
                graph_context_available=graph_available,
                retrieval_context=retrieval_context,
                context=context,
            )
        )

    return fit_sources_to_budget(sources)
