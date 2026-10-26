"""Research profile endpoints backed by LangGraph Store."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.agent.memory import MemoryService
from app.agent.service import agent_service
from app.models.orm import User
from app.db import get_session
from app.repositories.conversation import conversation_repository

router = APIRouter(prefix="/api/v2/profile", tags=["profile"])


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    scope: str = Field(default="thread", pattern="^(global|thread)$")
    thread_id: str | None = None
    user_id: str | None = None


class SuggestionDecision(BaseModel):
    user_id: str | None = None
    thread_id: str = ""


async def _thread_scope(
    session: AsyncSession, user: User, thread_id: str | None, *, required: bool = False,
) -> str:
    value = (thread_id or "").strip()
    if not value:
        if required:
            raise HTTPException(422, "请选择研究会话后再保存或处理会话画像。")
        return ""
    thread = await conversation_repository.get_thread(session, value, user_id=user.id)
    if thread is None:
        raise HTTPException(404, "研究会话不存在或不可访问。")
    return value


async def _memory_service() -> MemoryService:
    try:
        await agent_service.initialize()
    except Exception as exc:
        raise HTTPException(503, "研究画像存储暂不可用，请稍后重试。") from exc
    store = agent_service.resources.store
    if store is None:
        raise HTTPException(503, "研究画像存储暂不可用，请稍后重试。")
    return MemoryService(store)


@router.get("")
async def get_profile(
    thread_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread_id = await _thread_scope(session, current_user, thread_id)
    service = await _memory_service()
    return await service.load(current_user.id, thread_id)


@router.put("")
async def update_profile(
    payload: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread_id = await _thread_scope(
        session, current_user, payload.thread_id, required=payload.scope == "thread",
    )
    service = await _memory_service()
    await service.save_profile(
        user_id=current_user.id,
        thread_id=thread_id,
        profile=payload.profile,
        scope=payload.scope,
    )
    return {"status": "saved"}


@router.get("/suggestions")
async def list_suggestions(
    thread_id: str = Query(default=""),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread_id = await _thread_scope(session, current_user, thread_id)
    service = await _memory_service()
    suggestions = await service.list_suggestions(current_user.id, thread_id)
    return {"suggestions": suggestions}


@router.post("/suggestions/{suggestion_id}/apply")
async def apply_suggestion(
    suggestion_id: str,
    payload: SuggestionDecision,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread_id = await _thread_scope(session, current_user, payload.thread_id, required=True)
    service = await _memory_service()
    suggestion = await service.decide_suggestion(
        user_id=current_user.id,
        thread_id=thread_id,
        suggestion_id=suggestion_id,
        action="apply",
    )
    return {"status": "applied" if suggestion else "not_found", "suggestion": suggestion}


@router.post("/suggestions/{suggestion_id}/ignore")
async def ignore_suggestion(
    suggestion_id: str,
    payload: SuggestionDecision,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread_id = await _thread_scope(session, current_user, payload.thread_id, required=True)
    service = await _memory_service()
    suggestion = await service.decide_suggestion(
        user_id=current_user.id,
        thread_id=thread_id,
        suggestion_id=suggestion_id,
        action="ignored",
    )
    return {"status": "ignored" if suggestion else "not_found", "suggestion": suggestion}

