"""LLM-based experiment recommendation service."""

import json
import logging

from openai import OpenAI

from app.config import settings
from app.models.recommendation import (
    RecommendationReport,
    RecommendationSource,
)
from app.prompts.recommendation import (
    RECOMMENDATION_SYSTEM,
    RECOMMENDATION_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

RECOMMENDATION_MODEL = settings.chat_model


def _build_openai_client() -> OpenAI:
    """Create an OpenAI client from application settings."""
    return OpenAI(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url,
    )


def _build_prompt(query: str, sources: list[RecommendationSource]) -> str:
    """Render the recommendation prompt from sources."""
    return RECOMMENDATION_USER_TEMPLATE.format(
        query=query,
        sources=json.dumps(
            [source.model_dump() for source in sources],
            ensure_ascii=False,
            sort_keys=True,
        ),
    )


def _call_openai(client: OpenAI, query: str, sources: list[RecommendationSource]) -> RecommendationReport:
    """Call OpenAI and validate its JSON response."""
    response = client.chat.completions.create(
        model=RECOMMENDATION_MODEL,
        messages=[
            {"role": "system", "content": RECOMMENDATION_SYSTEM},
            {"role": "user", "content": _build_prompt(query, sources)},
        ],
        response_format={"type": "json_object"},
        temperature=0.2,
    )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("OpenAI returned an empty recommendation response")

    raw_report = json.loads(content)
    return RecommendationReport.model_validate(raw_report)


def generate_recommendations(
    query: str,
    sources: list[RecommendationSource],
    client: OpenAI | None = None,
) -> RecommendationReport:
    """Generate a structured experiment recommendation report."""
    if not sources:
        raise ValueError("Recommendation generation requires at least one source")
    if client is None:
        client = _build_openai_client()
    return _call_openai(client, query, sources)
