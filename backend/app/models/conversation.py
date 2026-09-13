"""Pydantic models for recommendation threads and messages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.models.profile import ProfileFields, ProfileFieldsPatch
from app.models.recommendation import RecommendationReport, RecommendationSource


MessageRole = Literal["user", "assistant", "system"]
MessageStatus = Literal["pending", "completed", "failed"]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ThreadRecord(BaseModel):
    """A persisted recommendation conversation thread."""

    id: str
    title: str = "新会话"
    summary: str = ""
    summary_updated_at: datetime | None = None
    thread_profile: ProfileFields = Field(default_factory=ProfileFields)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    message_count: int = 0


class MessageRecord(BaseModel):
    """A persisted message in a recommendation thread."""

    id: str
    thread_id: str
    role: MessageRole
    content: str = ""
    status: MessageStatus = "pending"
    report: RecommendationReport | None = None
    sources: list[RecommendationSource] = Field(default_factory=list)
    memory: dict[str, Any] = Field(default_factory=dict)
    rewritten_query: str | None = None
    error: str | None = None
    reply_to_message_id: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)


class ThreadCreateRequest(BaseModel):
    """Payload for creating a recommendation thread."""

    title: str | None = None
    thread_profile: ProfileFields | None = None


class ThreadUpdateRequest(BaseModel):
    """Partial update payload for a recommendation thread."""

    title: str | None = None
    summary: str | None = None
    summary_updated_at: datetime | None = None
    thread_profile: ProfileFieldsPatch | None = None


class MessageCreateRequest(BaseModel):
    """Payload for creating a user message or retrying a failed turn."""

    content: str | None = Field(default=None, min_length=1)
    top_k: int = Field(default=5, ge=1, le=10)
    retry_message_id: str | None = None

    @model_validator(mode="after")
    def validate_source(self) -> "MessageCreateRequest":
        if self.content is None and self.retry_message_id is None:
            raise ValueError("content or retry_message_id is required")
        return self


class ThreadDetailResponse(BaseModel):
    """Thread metadata and its chronological messages."""

    thread: ThreadRecord
    messages: list[MessageRecord] = Field(default_factory=list)


class RecommendationTurnResponse(BaseModel):
    """Result of one recommendation turn."""

    thread: ThreadRecord
    user_message: MessageRecord
    assistant_message: MessageRecord | None = None
    sources: list[RecommendationSource] = Field(default_factory=list)
    report: RecommendationReport | None = None
    memory: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
