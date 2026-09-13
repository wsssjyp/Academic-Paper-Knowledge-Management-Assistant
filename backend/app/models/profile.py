"""Pydantic models for research profiles and profile suggestions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


ProfileSuggestionStatus = Literal["pending", "applied", "ignored"]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProfileFields(BaseModel):
    """Editable fields shared by global and thread-local profiles."""

    research_directions: list[str] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)
    data_constraints: list[str] = Field(default_factory=list)
    method_preferences: list[str] = Field(default_factory=list)
    fixed_papers: list[str] = Field(default_factory=list)
    custom_fields: dict[str, str] = Field(default_factory=dict)


class ProfileFieldsPatch(BaseModel):
    """Partial profile fields accepted by PATCH endpoints."""

    research_directions: list[str] | None = None
    resources: list[str] | None = None
    data_constraints: list[str] | None = None
    method_preferences: list[str] | None = None
    fixed_papers: list[str] | None = None
    custom_fields: dict[str, str] | None = None


class ResearchProfile(ProfileFields):
    """Persisted global research profile."""

    id: str = "default"
    user_id: str | None = None
    field_sources: dict[str, str] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=_utc_now)


class ProfileSuggestion(BaseModel):
    """A field update suggested by conversation memory."""

    id: str
    field_key: str
    value: Any
    source_thread_id: str | None = None
    source_message_id: str | None = None
    status: ProfileSuggestionStatus = "pending"
    created_at: datetime = Field(default_factory=_utc_now)


# Compatibility aliases for callers that use request-oriented names.
ResearchProfilePatch = ProfileFieldsPatch
ProfileUpdateRequest = ProfileFieldsPatch
