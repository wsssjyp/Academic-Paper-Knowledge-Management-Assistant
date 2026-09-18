"""Approval-gated graph relationship creation tool."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator

from app.agent.tools.base import (
    BaseTool,
    IdempotencyStrategy,
    RecoveryStrategy,
    ToolExecutionError,
    ToolMetadata,
    ToolResult,
    ToolRiskLevel,
)
from app.services.graph_store import graph_store


class CreateGraphRelationArgs(BaseModel):
    relation_type: Literal[
        "BELONGS_TO",
        "PROPOSES",
        "COMPARES_WITH",
        "IMPROVES_ON",
    ]
    source_type: Literal["Paper", "Method"]
    source_id: str
    target_type: Literal["Direction", "Method"]
    target_name: str

    @model_validator(mode="after")
    def validate_relation_shape(self) -> "CreateGraphRelationArgs":
        expected: dict[str, tuple[str, str]] = {
            "BELONGS_TO": ("Paper", "Direction"),
            "PROPOSES": ("Paper", "Method"),
            "COMPARES_WITH": ("Paper", "Method"),
            "IMPROVES_ON": ("Method", "Method"),
        }
        source, target = expected[self.relation_type]
        if self.source_type != source or self.target_type != target:
            raise ValueError(
                f"{self.relation_type} requires {source} -> {target}"
            )
        if not self.source_id.strip() or not self.target_name.strip():
            raise ValueError("source_id and target_name are required")
        return self


class CreateGraphRelationTool(BaseTool[CreateGraphRelationArgs]):
    metadata = ToolMetadata(
        name="create_graph_relation",
        description="Create one whitelisted relation in the paper knowledge graph.",
        args_model=CreateGraphRelationArgs,
        read_only=False,
        side_effect=True,
        risk_level=ToolRiskLevel.MEDIUM,
        requires_approval=True,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RECONCILE,
        timeout_ms=20_000,
        max_retries=0,
        evidence_supported=False,
    )

    def __init__(self, store=None) -> None:
        self.graph_store = store or graph_store

    async def execute(self, args: CreateGraphRelationArgs) -> ToolResult:
        try:
            data = await self.graph_store.create_relationship(
                args.relation_type,
                args.source_type,
                args.source_id,
                args.target_type,
                args.target_name,
            )
        except ValueError as exc:
            raise ToolExecutionError(str(exc)) from exc
        return ToolResult(
            data=data,
            summary=(
                f"Created {args.relation_type} "
                f"from {args.source_id} to {args.target_name}"
            ),
        )
