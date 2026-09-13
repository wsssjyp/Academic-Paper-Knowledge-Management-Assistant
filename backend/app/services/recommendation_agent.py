"""LLM-based experiment recommendation service."""

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from openai import OpenAI

from app.config import settings
from app.models.recommendation import (
    RecommendationReport,
    RecommendationSource,
)
from app.prompts.recommendation import (
    RECOMMENDATION_MEMORY_TEMPLATE,
    RECOMMENDATION_SYSTEM,
    RECOMMENDATION_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

RECOMMENDATION_MODEL = settings.chat_model
MESSAGE_MEMORY_FIELDS = ("role", "content", "status", "created_at")
MEMORY_FIELDS = (
    "recent_messages",
    "summary",
    "global_profile",
    "thread_profile",
)


def _build_openai_client() -> OpenAI:
    """Create an OpenAI client from application settings."""
    return OpenAI(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url,
    )


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _sanitize_recent_message(value: Any) -> dict[str, Any]:
    """Keep only conversational fields from a history message."""
    data = _jsonable(value)
    if not isinstance(data, Mapping):
        return {"role": "unknown", "content": str(value)}
    return {
        field: data[field]
        for field in MESSAGE_MEMORY_FIELDS
        if field in data
    }


def _sanitize_memory(memory: Mapping[str, Any] | None) -> dict[str, Any]:
    """Remove all retrieval evidence before it enters the generation prompt."""
    data = _jsonable(memory or {})
    if not isinstance(data, Mapping):
        return {}
    sanitized = {
        field: data[field]
        for field in MEMORY_FIELDS
        if field in data and field != "recent_messages"
    }
    recent_messages = data.get("recent_messages")
    sanitized["recent_messages"] = (
        [
            _sanitize_recent_message(message)
            for message in recent_messages
        ]
        if isinstance(recent_messages, list)
        else []
    )
    return sanitized


def _build_prompt(
    query: str,
    sources: list[RecommendationSource],
    rewritten_query: str | None = None,
    history: Sequence[Any] | None = None,
    memory: Mapping[str, Any] | None = None,
) -> str:
    """Render the recommendation prompt from sources."""
    prompt = RECOMMENDATION_USER_TEMPLATE.format(
        query=query,
        sources=json.dumps(
            [source.model_dump(mode="json") for source in sources],
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    if rewritten_query is None and history is None and memory is None:
        return prompt

    memory_data = _sanitize_memory(memory)
    if history is not None:
        memory_data["recent_messages"] = [
            _sanitize_recent_message(message)
            for message in history
        ]
    return prompt + RECOMMENDATION_MEMORY_TEMPLATE.format(
        rewritten_query=rewritten_query or query,
        memory=json.dumps(
            _jsonable(memory_data),
            ensure_ascii=False,
            sort_keys=True,
        ),
    )


def _call_openai(
    client: OpenAI,
    query: str,
    sources: list[RecommendationSource],
    rewritten_query: str | None = None,
    history: Sequence[Any] | None = None,
    memory: Mapping[str, Any] | None = None,
) -> RecommendationReport:
    """Call OpenAI and validate its JSON response."""
    response = client.chat.completions.create(
        model=RECOMMENDATION_MODEL,
        messages=[
            {"role": "system", "content": RECOMMENDATION_SYSTEM},
            {
                "role": "user",
                "content": _build_prompt(
                    query,
                    sources,
                    rewritten_query=rewritten_query,
                    history=history,
                    memory=memory,
                ),
            },
        ],
        response_format={"type": "json_object"},
        temperature=0.2,
    )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("OpenAI returned an empty recommendation response")

    raw_report = json.loads(content)
    report = RecommendationReport.model_validate(raw_report)
    return _validate_related_papers(report, sources)


def _validate_related_papers(
    report: RecommendationReport,
    sources: Sequence[RecommendationSource],
) -> RecommendationReport:
    """Keep only source-backed paper IDs and drop unsupported experiments."""
    valid_paper_ids = {source.paper_id for source in sources}
    experiments = []
    for experiment in report.experiments:
        related_papers: list[str] = []
        seen: set[str] = set()
        for paper_id in experiment.related_papers:
            if paper_id not in valid_paper_ids or paper_id in seen:
                continue
            seen.add(paper_id)
            related_papers.append(paper_id)
        if not related_papers:
            continue
        experiments.append(
            experiment.model_copy(update={"related_papers": related_papers})
        )
    return report.model_copy(update={"experiments": experiments})


def generate_recommendations(
    query: str,
    sources: list[RecommendationSource],
    client: OpenAI | None = None,
    rewritten_query: str | None = None,
    history: Sequence[Any] | None = None,
    memory: Mapping[str, Any] | None = None,
) -> RecommendationReport:
    """Generate a structured experiment recommendation report."""
    if not sources:
        raise ValueError("Recommendation generation requires at least one source")
    if client is None:
        client = _build_openai_client()
    return _call_openai(
        client,
        query,
        sources,
        rewritten_query=rewritten_query,
        history=history,
        memory=memory,
    )
