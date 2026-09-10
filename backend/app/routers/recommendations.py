"""Experiment recommendation API."""

import logging

from fastapi import APIRouter, HTTPException

from app.models.recommendation import (
    RecommendationRequest,
    RecommendationResponse,
    RecommendationSource,
)
from app.services.graph_store import graph_store
from app.services.recommendation_agent import generate_recommendations
from app.services.vector_store import vector_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])


@router.post("", response_model=RecommendationResponse)
async def create_recommendations(request: RecommendationRequest) -> RecommendationResponse:
    """Retrieve relevant papers and generate experiment suggestions."""
    retrieved = vector_store.hybrid_search(request.query, k=request.top_k)
    if not retrieved:
        raise HTTPException(
            status_code=404,
            detail="No relevant papers found. Upload papers before requesting recommendations.",
        )

    sources: list[RecommendationSource] = []
    for result in retrieved:
        context = await graph_store.get_research_context(result["paper_id"])
        if context["paper"] is None:
            continue
        sources.append(
            RecommendationSource(
                paper_id=result["paper_id"],
                title=result.get("title", ""),
                rank=result.get("rank", 0),
                score=result.get("score", 0.0),
                context=context,
            )
        )

    if not sources:
        raise HTTPException(status_code=404, detail="Retrieved papers have no graph context.")

    try:
        report = generate_recommendations(request.query, sources)
    except Exception as exc:
        logger.error("Recommendation generation failed: %s", exc)
        raise HTTPException(status_code=502, detail="Recommendation generation failed.")

    return RecommendationResponse(
        query=request.query,
        sources=sources,
        report=report,
    )
