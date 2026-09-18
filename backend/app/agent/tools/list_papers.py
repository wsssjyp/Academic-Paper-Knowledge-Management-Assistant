"""List paper summaries from the knowledge graph."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.agent.tools.base import (
    BaseTool,
    IdempotencyStrategy,
    RecoveryStrategy,
    ToolMetadata,
    ToolResult,
    ToolRiskLevel,
)
from app.services.graph_store import graph_store


class ListPapersArgs(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


class ListPapersTool(BaseTool[ListPapersArgs]):
    metadata = ToolMetadata(
        name="list_papers",
        description="List indexed papers and their structured tags.",
        args_model=ListPapersArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        timeout_ms=15_000,
        max_retries=1,
        evidence_supported=False,
    )

    def __init__(self, store=None) -> None:
        self.graph_store = store or graph_store

    async def execute(self, args: ListPapersArgs) -> ToolResult:
        papers = await self.graph_store.list_papers()
        return ToolResult(
            data={"papers": papers[: args.limit]},
            summary=f"Listed {min(len(papers), args.limit)} papers",
            usage={"total_papers": len(papers)},
        )
