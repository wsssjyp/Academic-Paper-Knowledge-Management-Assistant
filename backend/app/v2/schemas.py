"""Pydantic request and response models for the v2 API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PaperResponse(BaseModel):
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


class ThreadCreate(BaseModel):
    title: str = Field(default="Untitled thread", max_length=300)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ThreadResponse(BaseModel):
    id: str
    user_id: str
    title: str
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


class RunCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=100_000)
    mode: str = Field(default="normal", pattern="^(simple|normal|complex)$")
    sync: bool = False


class RunResponse(BaseModel):
    id: str
    thread_id: str
    user_id: str
    status: str
    mode: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    state: dict[str, Any]
    error: str | None
    created_at: datetime
    updated_at: datetime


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


class FinalAnswer(BaseModel):
    summary: str
    claims: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
