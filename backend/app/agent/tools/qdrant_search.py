"""Qdrant dense and BM25 hybrid retrieval tool."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from app.agent.tools.base import (
    BaseTool,
    IdempotencyStrategy,
    RecoveryStrategy,
    ToolMetadata,
    ToolResult,
    ToolRiskLevel,
)
from app.agent.tools.evidence import qdrant_evidence
from app.services.vector_store import vector_store


class QdrantHybridSearchArgs(BaseModel):
    query: str = Field(min_length=1)
    k: int = Field(default=10, ge=1, le=50)


class QdrantHybridSearchTool(BaseTool[QdrantHybridSearchArgs]):
    metadata = ToolMetadata(
        name="qdrant_hybrid_search",
        description="Retrieve paper candidates with dense and BM25 RRF search.",
        args_model=QdrantHybridSearchArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        timeout_ms=30_000,
        max_retries=1,
        rate_limit={
            "window_seconds": 60,
            "max_calls": 30,
            "scope": "tool",
        },
        evidence_supported=True,
        cost_estimate=0.001,
    )
    evidence_extractor = qdrant_evidence

    def __init__(self, store=None) -> None:
        self.vector_store = store or vector_store

    async def execute(self, args: QdrantHybridSearchArgs) -> ToolResult:
        results = await asyncio.to_thread(
            self.vector_store.hybrid_search,
            args.query,
            args.k,
        )
        return ToolResult(
            data={"query": args.query, "k": args.k, "results": results},
            summary=f"Retrieved {len(results)} paper candidates",
            usage={"candidate_count": len(results)},
        )
