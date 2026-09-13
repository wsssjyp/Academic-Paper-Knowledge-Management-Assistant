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
        abstract = str(result.get("abstract") or "")
        try:
            context = await graph_store.get_research_context(result["paper_id"])
        except Exception as exc:
            logger.warning(
                "Graph context unavailable for paper %s: %s",
                result["paper_id"],
                exc,
            )
            context = {"paper": None, "edges": [], "nodes": []}
        if context.get("paper") is None:
            graph_context_available = False
            context = {
                "paper": {
                    "paper_id": result["paper_id"],
                    "title": result.get("title", ""),
                    "abstract": abstract,
                },
                "edges": [],
                "nodes": [],
            }
        else:
            graph_context_available = True
            if not abstract:
                abstract = context["paper"].get("abstract", "")

        sources.append(
            RecommendationSource(
                paper_id=result["paper_id"],
                title=result.get("title", ""),
                abstract=abstract,
                rank=result.get("rank", 0),
                score=result.get("score", 0.0),
                graph_context_available=graph_context_available,
                retrieval_context={
                    "source": "qdrant",
                    "title": result.get("title", ""),
                    "abstract": abstract,
                },
                context=context,
            )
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
