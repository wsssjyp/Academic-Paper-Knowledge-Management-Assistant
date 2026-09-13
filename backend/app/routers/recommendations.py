"""Experiment recommendation API."""

import logging

from fastapi import APIRouter, HTTPException

from app.models.recommendation import (
    RecommendationRequest,
    RecommendationResponse,
)
from app.services.recommendation_agent import generate_recommendations
from app.services.recommendation_context import retrieve_sources

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])


@router.post("", response_model=RecommendationResponse)
async def create_recommendations(request: RecommendationRequest) -> RecommendationResponse:
    """Retrieve relevant papers and generate experiment suggestions."""
    sources = await retrieve_sources(request.query, request.top_k)
    if not sources:
        raise HTTPException(
            status_code=404,
            detail="No relevant papers found. Upload papers before requesting recommendations.",
        )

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
