"""Research profile endpoints backed by LangGraph Store."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.v2.auth import get_current_user
from app.v2.agent.memory import MemoryService
from app.v2.agent.service import agent_service
from app.v2.models import User

router = APIRouter(prefix="/api/v2/profile", tags=["profile"])


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    scope: str = Field(default="thread", pattern="^(global|thread)$")
    thread_id: str | None = None
    user_id: str | None = None


class SuggestionDecision(BaseModel):
    user_id: str | None = None
    thread_id: str = ""


@router.get("")
async def get_profile(
    thread_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"global_profile": {}, "thread_profile": {}, "summary": {}}
    return await MemoryService(store).load(current_user.id, thread_id or "")


@router.put("")
async def update_profile(
    payload: ProfileUpdate,
    current_user: User = Depends(get_current_user),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"status": "unavailable"}
    service = MemoryService(store)
    await service.save_profile(
        user_id=current_user.id,
        thread_id=payload.thread_id or "",
        profile=payload.profile,
        scope=payload.scope,
    )
    return {"status": "saved"}


@router.get("/suggestions")
async def list_suggestions(
    thread_id: str = Query(default=""),
    current_user: User = Depends(get_current_user),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"suggestions": []}
    service = MemoryService(store)
    suggestions = await service.list_suggestions(current_user.id, thread_id)
    return {"suggestions": suggestions}


@router.post("/suggestions/{suggestion_id}/apply")
async def apply_suggestion(
    suggestion_id: str,
    payload: SuggestionDecision,
    current_user: User = Depends(get_current_user),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"status": "unavailable"}
    service = MemoryService(store)
    suggestion = await service.decide_suggestion(
        user_id=current_user.id,
        thread_id=payload.thread_id,
        suggestion_id=suggestion_id,
        action="apply",
    )
    return {"status": "applied" if suggestion else "not_found", "suggestion": suggestion}


@router.post("/suggestions/{suggestion_id}/ignore")
async def ignore_suggestion(
    suggestion_id: str,
    payload: SuggestionDecision,
    current_user: User = Depends(get_current_user),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"status": "unavailable"}
    service = MemoryService(store)
    suggestion = await service.decide_suggestion(
        user_id=current_user.id,
        thread_id=payload.thread_id,
        suggestion_id=suggestion_id,
        action="ignored",
    )
    return {"status": "ignored" if suggestion else "not_found", "suggestion": suggestion}

