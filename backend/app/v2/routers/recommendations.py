"""Experiment recommendation endpoint for v2."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.v2.agent.memory import MemoryService
from app.v2.agent.service import agent_service
from app.v2.auth import get_current_user
from app.v2.models import User
from app.models.recommendation import (
    RecommendationRequest,
    RecommendationResponse,
)
from app.v2.services.recommendations import recommendation_service

router = APIRouter(prefix="/api/v2/recommendations", tags=["recommendations"])


@router.post("", response_model=RecommendationResponse)
async def create_recommendations(
    request: RecommendationRequest,
    current_user: User = Depends(get_current_user),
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
        memory = {}
        if request.thread_id:
            await agent_service.initialize()
            if agent_service.resources.store is not None:
                memory = await MemoryService(
                    agent_service.resources.store
                ).load(current_user.id, request.thread_id)
        report = await recommendation_service.generate(
            request.query,
            sources,
            memory=memory,
        )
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

