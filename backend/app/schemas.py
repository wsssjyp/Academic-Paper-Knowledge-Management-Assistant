"""Pydantic request and response models for the API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class IngestionProgress(BaseModel):
    batches_total: int = 0
    batches_completed: int = 0
    stage: str
    attempts: int
    next_retry_at: datetime | None = None
    error_code: str | None = None


class PaperResponse(BaseModel):
    ingestion: IngestionProgress | None = None
    model_config = ConfigDict(from_attributes=True)

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    abstract: str = ""
    arxiv_id: str | None = None
    filename: str
    status: str
    error: str | None = None
    tags: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class UploadAccepted(BaseModel):
    upload_id: str
    paper_id: str
    status: Literal["queued"]
    message: str = "Ingestion queued"


class AuthRegister(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=200)


class AuthLogin(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class AuthUserResponse(BaseModel):
    id: str
    username: str | None = None
    display_name: str


class ThreadCreate(BaseModel):
    title: str = Field(default="Untitled thread", max_length=300)
    project_id: str | None = Field(default=None, min_length=1, max_length=36)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ThreadUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    archived: bool | None = None


class ThreadResponse(BaseModel):
    id: str
    user_id: str
    title: str
    project_id: str | None = None
    graph_version: str = "phase20-v1"
    active_run_id: str | None = None
    archived_at: datetime | None = None
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)


class MessageResponse(BaseModel):
    id: str
    thread_id: str
    role: str
    content: str
    metadata: dict[str, Any]
    created_at: datetime


class ResearchOptions(BaseModel):
    allow_external_search: bool = False
    retrieval_top_k: int = Field(default=5, ge=1, le=20)
    selected_paper_ids: list[str] = Field(default_factory=list, max_length=100)
    selected_material_ids: list[str] = Field(default_factory=list, max_length=100)


class RunBudgetOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_tokens: int | None = Field(default=None, gt=0)
    max_cost: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_iterations: int = Field(default=32, gt=0)
    max_tool_calls: int = Field(default=64, gt=0)
    max_time_ms: int = Field(default=600000, gt=0)


class BudgetRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checkpoint_id: str | None = None
    budget: RunBudgetOptions | None = None


class RunCreate(BaseModel):
    budget: RunBudgetOptions | None = None
    research_options: ResearchOptions = Field(default_factory=ResearchOptions)
    goal: str = Field(min_length=1, max_length=100_000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)
    mode: str = Field(default="normal", pattern="^(simple|normal|complex)$")
    kind: Literal["sync", "async"] = "async"
    sync: bool | None = None
    project_id: str | None = Field(default=None, min_length=1, max_length=36)
    task_type: Literal["analysis", "writing", "compile"] | None = None
    target_path: str | None = Field(default=None, max_length=300)
    target_range: dict[str, int] | None = None
    draft_revision: int | None = Field(default=None, ge=0)
    attachment_ids: list[str] = Field(default_factory=list, max_length=100)

    def effective_kind(self) -> Literal["sync", "async"]:
        if self.sync is None:
            return self.kind
        return "sync" if self.sync else "async"


class RunResponse(BaseModel):
    id: str
    thread_id: str
    user_id: str
    status: str
    mode: str
    kind: str
    delivery_status: str
    queue_sequence: int | None = None
    user_message_id: str | None = None
    checkpoint_id: str | None = None
    artifact_id: str | None = None
    parent_run_id: str | None = None
    done: bool = False
    delivered: bool = False
    input: dict[str, Any]
    output: dict[str, Any] | None
    state: dict[str, Any]
    error: str | None
    created_at: datetime
    updated_at: datetime
    done_at: datetime | None = None
    delivered_at: datetime | None = None


class ArtifactResponse(BaseModel):
    id: str
    thread_id: str
    run_id: str
    kind: str
    mime_type: str
    size_bytes: int
    expires_at: datetime | None = None
    created_at: datetime


class ApprovalDecision(BaseModel):
    tool_call_id: str = Field(min_length=1, max_length=200)
    action: Literal["approve", "reject"]


class ResumeRunRequest(BaseModel):
    interrupt_id: str | None = Field(default=None, min_length=1, max_length=200)
    checkpoint_id: str | None = Field(default=None, min_length=1, max_length=200)
    type: Literal["approval", "information_request", "workspace_authorization", "context_recovery", "intent_recovery"] = "approval"
    decisions: list[ApprovalDecision] = Field(default_factory=list, max_length=20)
    information: str | None = Field(default=None, max_length=100_000)
    approved: bool | None = None
    reason: str = Field(default="", max_length=2000)


class EventResponse(BaseModel):
    id: int
    run_id: str
    seq: int
    type: str
    event_key: str | None = None
    parent_id: str | None = None
    status: str | None = None
    payload: dict[str, Any]
    created_at: datetime


class ExperimentSuggestion(BaseModel):
    id: str = ""
    title: str
    objective: str
    rationale: str
    methods: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    evaluation: str
    evidence_ids: list[str] = Field(default_factory=list)


class FinalAnswer(BaseModel):
    experiments: list[ExperimentSuggestion] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    summary: str
    claims: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    candidate_versions: list[dict[str, Any]] = Field(default_factory=list)
    missing_facts: list[str] = Field(default_factory=list)
