"""Pydantic models for the autonomous Agent persistence layer."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    PAUSED = "PAUSED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_RUN_STATUSES = {
    RunStatus.SUCCEEDED,
    RunStatus.FAILED,
    RunStatus.CANCELLED,
}


class TurnType(StrEnum):
    USER = "user"
    CLARIFICATION = "clarification"


class PlanStatus(StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


class StepStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


class ToolCallStatus(StrEnum):
    PENDING = "PENDING"
    EXECUTING = "EXECUTING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    CANCELLED = "CANCELLED"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class MemoryScopeType(StrEnum):
    GLOBAL = "global"
    THREAD = "thread"
    RUN = "run"


class FailureCode(StrEnum):
    INPUT_INVALID = "INPUT_INVALID"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    TOOL_TIMEOUT = "TOOL_TIMEOUT"
    TOOL_EXECUTION_ERROR = "TOOL_EXECUTION_ERROR"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ControlCode(StrEnum):
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    CANCELLED = "CANCELLED"


class ConversationRecord(BaseModel):
    id: str
    legacy_thread_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TurnRecord(BaseModel):
    id: str
    conversation_id: str
    parent_turn_id: str | None = None
    resumes_run_id: str | None = None
    type: TurnType
    content: str = ""
    created_at: datetime = Field(default_factory=utc_now)


class JobRecord(BaseModel):
    id: str
    conversation_id: str
    root_turn_id: str
    status: JobStatus = JobStatus.QUEUED
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class RunRecord(BaseModel):
    id: str
    job_id: str
    root_turn_id: str
    plan_id: str | None = None
    plan_version: int | None = None
    mode: str = "fixed"
    status: RunStatus = RunStatus.RUNNING
    failure_code: FailureCode | None = None
    control_code: ControlCode | None = None
    actor_id: str = "local"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PlanRecord(BaseModel):
    id: str
    turn_id: str
    version: int = 1
    mode: str = "fixed"
    status: PlanStatus = PlanStatus.ACTIVE
    summary: str = ""
    expected_outcome: str = ""
    estimated_steps: int = 1
    created_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = None


class StepRecord(BaseModel):
    id: str
    plan_id: str
    action_id: str
    tool_name: str
    args_json: dict[str, Any] = Field(default_factory=dict)
    status: StepStatus = StepStatus.PENDING
    dependencies_json: list[str] = Field(default_factory=list)
    max_retries: int = 0
    expected_output_schema_json: dict[str, Any] | None = None
    evidence_refs_json: list[str] = Field(default_factory=list)
    supersedes_step_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)


class ToolCallRecord(BaseModel):
    id: str
    run_id: str
    step_id: str
    action_id: str
    tool_name: str
    args_json: dict[str, Any] = Field(default_factory=dict)
    arguments_snapshot_json: dict[str, Any] = Field(default_factory=dict)
    status: ToolCallStatus = ToolCallStatus.PENDING
    attempt: int = 1
    idempotency_key: str
    result_json: dict[str, Any] | None = None
    error_json: dict[str, Any] | None = None
    evidence_refs_json: list[str] = Field(default_factory=list)
    approval_id: str | None = None
    actor_id: str = "local"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)


class ApprovalRecord(BaseModel):
    id: str
    run_id: str
    tool_call_id: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    requested_at: datetime = Field(default_factory=utc_now)
    decided_at: datetime | None = None
    actor_id: str = "local"
    decision_reason: str | None = None


class CheckpointRecord(BaseModel):
    id: str
    run_id: str
    version: int
    status: RunStatus
    mode: str
    payload_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class AgentEventRecord(BaseModel):
    id: str
    run_id: str
    seq: int
    event_type: str
    payload_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class EvidenceRecord(BaseModel):
    id: str
    run_id: str
    step_id: str | None = None
    tool_call_id: str | None = None
    source_type: str
    paper_id: str | None = None
    chunk_id: str | None = None
    page: int | None = None
    excerpt: str
    score: float | None = None
    graph_path: list[str] | None = None
    content_hash: str
    seq: int
    created_at: datetime = Field(default_factory=utc_now)


class MemoryVersionRecord(BaseModel):
    id: str
    scope_type: MemoryScopeType
    scope_id: str
    version: int
    snapshot_json: dict[str, Any] = Field(default_factory=dict)
    source_refs_json: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
