"""Experiment recommendation endpoint for v2."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.models.recommendation import (
    RecommendationRequest,
    RecommendationResponse,
)
from app.v2.services.recommendations import recommendation_service

router = APIRouter(prefix="/api/v2/recommendations", tags=["recommendations"])


@router.post("", response_model=RecommendationResponse)
async def create_recommendations(
    request: RecommendationRequest,
) -> RecommendationResponse:
    try:
        sources = await recommendation_service.retrieve(
            request.query,
            request.top_k,
        )
        if not sources:
            raise HTTPException(
                status_code=404,
                detail="No relevant papers found.",
            )
        report = await recommendation_service.generate(request.query, sources)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Recommendation generation failed: {exc}",
        ) from exc
    return RecommendationResponse(
        query=request.query,
        sources=sources,
        report=report,
    )

