"""Authenticated structured-memory management; IDs never confer ownership."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.auth import get_current_user
from app.agent.memory.structured import structured_memory
from app.models.orm import User

router = APIRouter(prefix="/api/v2/memory", tags=["memory"])


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=160)


class EntryCreate(Mutation):
    project_id: str | None = None
    content: str = Field(min_length=1, max_length=20000)
    kind: Literal["fact", "preference", "decision", "todo", "suggestion", "legacy_candidate"] = "fact"
    fact_key: str = Field(default="", max_length=200)
    scope: Literal["project", "global"] = "project"
    global_explicit: bool = False
    source: dict[str, Any] | None = None
    valid_until: datetime | None = None
    valid_from: datetime | None = None
    target_id: str | None = None
    correction_quote: str | None = Field(default=None, max_length=20000)


class EntryEdit(Mutation):
    content: str = Field(min_length=1, max_length=20000)
    kind: Literal["fact", "preference", "decision", "todo", "suggestion", "legacy_candidate"] | None = None
    fact_key: str | None = Field(default=None, max_length=200)
    source: dict[str, Any] | None = None
    valid_until: datetime | None = None
    valid_from: datetime | None = None
    correction_quote: str | None = Field(default=None, max_length=20000)


class ModeEdit(Mutation):
    mode: Literal["off", "shadow", "on"]
    experiment_group: str | None = Field(default=None, max_length=64)


class MemorySearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    query: str = Field(min_length=1, max_length=12000)
    top_k: int = Field(default=12, ge=1, le=12)
    char_budget: int = Field(default=16000, ge=256, le=16000)


@router.post("/search")
async def search_memory(payload: MemorySearch, user: User = Depends(get_current_user)):
    from app.agent.memory.recall import recall_memory
    return await recall_memory(user.id, payload.project_id, payload.query, limit=payload.top_k,
        char_budget=payload.char_budget)


@router.get("/entries")
async def list_entries(project_id: str | None = None, status: str | None = None,
                       kind: str | None = None, cursor: str | None = None,
                       limit: int = Query(50, ge=1, le=200), include_global: bool = False,
                       user: User = Depends(get_current_user)):
    return await structured_memory.list_entries(user.id, project_id, status=status, kind=kind, cursor=cursor,
        limit=limit, include_global=include_global)


@router.post("/entries")
async def create_entry(payload: EntryCreate, user: User = Depends(get_current_user)):
    values = payload.model_dump()
    project_id = values.pop("project_id")
    values["source"] = values["source"] or {"kind": "manual", "excerpt": payload.content}
    return await structured_memory.submit(user.id, project_id, **values)


@router.get("/entries/{entry_id}")
async def get_entry(entry_id: str, user: User = Depends(get_current_user)):
    return await structured_memory.get_entry(user.id, entry_id)


@router.patch("/entries/{entry_id}")
async def edit_entry(entry_id: str, payload: EntryEdit, user: User = Depends(get_current_user)):
    previous = await structured_memory.get_entry(user.id, entry_id)
    values = payload.model_dump(exclude_unset=True)
    values["kind"] = values.get("kind") or previous["kind"]
    values["fact_key"] = values.get("fact_key") if values.get("fact_key") is not None else previous["fact_key"]
    values["source"] = values.get("source") or {"kind": "manual", "excerpt": payload.content}
    values.setdefault("valid_until", previous["valid_until"])
    values.setdefault("valid_from", previous["valid_from"])
    return await structured_memory.submit(user.id, previous["project_id"], scope=previous["scope"],
        global_explicit=previous["scope"] == "global", target_id=entry_id, **values)


@router.get("/entries/{entry_id}/sources")
async def entry_sources(entry_id: str, user: User = Depends(get_current_user)):
    return await structured_memory.sources(user.id, entry_id)


@router.post("/entries/{entry_id}/{action}")
async def entry_action(entry_id: str, action: str, payload: Mutation, user: User = Depends(get_current_user)):
    return await structured_memory.action(user.id, entry_id, action, **payload.model_dump())


@router.get("/projects/{project_id}/mode")
async def get_mode(project_id: str, user: User = Depends(get_current_user)):
    return await structured_memory.mode_view(user.id, project_id)


@router.put("/projects/{project_id}/mode")
async def set_mode(project_id: str, payload: ModeEdit, user: User = Depends(get_current_user)):
    return await structured_memory.set_mode(user.id, project_id, **payload.model_dump())


@router.get("/projects/{project_id}/status")
async def memory_status(project_id: str, user: User = Depends(get_current_user)):
    return await structured_memory.status(user.id, project_id)


@router.post("/source-jobs/{job_id}/retry")
async def retry_source_job(job_id: str, payload: Mutation, user: User = Depends(get_current_user)):
    return await structured_memory.retry_source_job(user.id, job_id, **payload.model_dump())
