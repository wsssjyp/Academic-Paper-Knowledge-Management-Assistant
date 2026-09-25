"""Research profile endpoints backed by LangGraph Store."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.v2.agent.memory import MemoryService
from app.v2.agent.service import agent_service

router = APIRouter(prefix="/api/v2/profile", tags=["profile"])


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    scope: str = Field(default="thread", pattern="^(global|thread)$")
    thread_id: str | None = None
    user_id: str = "default_user"


@router.get("")
async def get_profile(
    thread_id: str | None = Query(default=None),
    user_id: str = Query(default="default_user"),
) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"global_profile": {}, "thread_profile": {}, "summary": {}}
    return await MemoryService(store).load(user_id, thread_id or "")


@router.put("")
async def update_profile(payload: ProfileUpdate) -> dict:
    await agent_service.initialize()
    store = agent_service.resources.store
    if store is None:
        return {"status": "unavailable"}
    service = MemoryService(store)
    await service.save_profile(
        user_id=payload.user_id,
        thread_id=payload.thread_id or "",
        profile=payload.profile,
        scope=payload.scope,
    )
    return {"status": "saved"}

