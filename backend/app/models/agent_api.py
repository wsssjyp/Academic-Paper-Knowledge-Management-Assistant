"""API-facing models for the autonomous Agent."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.models.agent import (
    AgentEventRecord,
    ApprovalRecord,
    ConversationRecord,
    EvidenceRecord,
    JobRecord,
    PlanRecord,
    RunRecord,
    StepRecord,
    ToolCallRecord,
)


class AgentConversationCreateRequest(BaseModel):
    legacy_thread_id: str | None = None


class AgentRunCreateRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=10_000)
    mode: str = "fixed"
    conversation_id: str | None = None


class AgentApprovalDecisionRequest(BaseModel):
    approved: bool
    reason: str | None = Field(default=None, max_length=2000)


class AgentRunDetail(BaseModel):
    run: RunRecord
    conversation: ConversationRecord
    job: JobRecord
    plan: PlanRecord | None = None
    steps: list[StepRecord] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    approvals: list[ApprovalRecord] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    answer: dict[str, Any] | None = None
    latest_event_seq: int = 0


class AgentEventResponse(BaseModel):
    event: AgentEventRecord


class AgentConversationDetail(BaseModel):
    conversation: ConversationRecord
    runs: list[RunRecord] = Field(default_factory=list)
