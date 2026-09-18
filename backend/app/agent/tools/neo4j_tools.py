"""Read-only Neo4j subgraph and research-context tools."""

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
from app.agent.tools.evidence import neo4j_evidence
from app.services.graph_store import graph_store


class PaperGraphArgs(BaseModel):
    paper_id: str = Field(min_length=1)


class Neo4jSubgraphQueryTool(BaseTool[PaperGraphArgs]):
    metadata = ToolMetadata(
        name="neo4j_subgraph_query",
        description="Read the one-hop knowledge graph subgraph for a paper.",
        args_model=PaperGraphArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        timeout_ms=15_000,
        max_retries=1,
        evidence_supported=True,
    )
    evidence_extractor = neo4j_evidence

    def __init__(self, store=None) -> None:
        self.graph_store = store or graph_store

    async def execute(self, args: PaperGraphArgs) -> ToolResult:
        data = await self.graph_store.get_paper_subgraph(args.paper_id)
        return ToolResult(
            data=data,
            summary=f"Read subgraph for {args.paper_id}",
        )


class Neo4jResearchContextTool(BaseTool[PaperGraphArgs]):
    metadata = ToolMetadata(
        name="neo4j_research_context",
        description="Read first- and second-hop research context for a paper.",
        args_model=PaperGraphArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        timeout_ms=15_000,
        max_retries=1,
        evidence_supported=True,
    )
    evidence_extractor = neo4j_evidence

    def __init__(self, store=None) -> None:
        self.graph_store = store or graph_store

    async def execute(self, args: PaperGraphArgs) -> ToolResult:
        data = await self.graph_store.get_research_context(args.paper_id)
        return ToolResult(
            data=data,
            summary=f"Read research context for {args.paper_id}",
        )
