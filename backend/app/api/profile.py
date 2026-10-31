"""Research profile endpoints backed by LangGraph Store."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.auth import get_current_user
from app.agent.memory import MemoryService
from app.agent.service import agent_service
from app.models.orm import User
from app.db import get_session
from app.repositories.conversation import conversation_repository
from app.agent.memory.structured import structured_memory
from app.models.structured_memory import MemoryProjectMode

router = APIRouter(prefix="/api/v2/profile", tags=["profile"])


class ProfileUpdate(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    scope: str = Field(default="thread", pattern="^(global|thread)$")
    thread_id: str | None = None
    user_id: str | None = None
    base_revision: int | None = Field(default=None, ge=0)
    base_entry_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


class SuggestionDecision(BaseModel):
    user_id: str | None = None
    thread_id: str = ""
    base_revision: int | None = Field(default=None, ge=0)
    base_entry_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


async def _authority_context(session, user_id, thread_id):
    """Project mode is server-owned; global edits govern any enabled project."""
    if thread_id:
        thread = await conversation_repository.get_thread(session, thread_id, user_id=user_id)
        project_id = getattr(thread, "project_id", None)
        mode = await structured_memory.mode(user_id, project_id, session=session) if project_id else "off"
        return project_id, mode
    modes = list(await session.scalars(select(MemoryProjectMode.mode).where(
        MemoryProjectMode.user_id == user_id, MemoryProjectMode.mode.in_(["shadow", "on"]))))
    return None, "on" if "on" in modes else "shadow" if modes else "off"


def _profile_value(entry):
    if not entry:
        return {}
    try:
        value = json.loads(entry["content"])["profile"]
        return value if isinstance(value, dict) else {}
    except (ValueError, KeyError, TypeError):
        raise HTTPException(409, "画像记忆格式冲突，请在记忆面板核对。")


def _meta(entry, mode):
    return {"entry_id": entry["id"] if entry else None, "revision": entry["revision"] if entry else 0, "mode": mode}


def _require_cas(payload):
    if payload.base_revision is None or not payload.idempotency_key:
        raise HTTPException(422, "画像修改需要基础版本和幂等键，请刷新页面后重试。")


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
    result = await service.load(current_user.id, thread_id)
    project_id, mode = await _authority_context(session, current_user.id, thread_id)
    global_entry = await structured_memory.profile_entry(current_user.id, None, session=session) if mode != "off" else None
    local_entry = await structured_memory.profile_entry(current_user.id, project_id, session=session) if mode != "off" and project_id else None
    result["memory_meta"] = {"global": _meta(global_entry, mode), "thread": _meta(local_entry, mode)}
    if mode == "on":
        # Legacy snapshots remain available for human history, never silently
        # promoted into the new model's authoritative preference projection.
        result["legacy_global_profile"] = result.get("global_profile", {})
        result["legacy_thread_profile"] = result.get("thread_profile", {})
        result["global_profile"], result["thread_profile"] = _profile_value(global_entry), _profile_value(local_entry)
    return result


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
    project_id, mode = await _authority_context(session, current_user.id, thread_id)
    if mode != "off":
        _require_cas(payload)
        destination = None if payload.scope == "global" else project_id
        if payload.scope == "thread" and not destination:
            raise HTTPException(422, "会话尚未绑定项目，不能保存项目画像。")
        result = await structured_memory.save_profile(current_user.id, destination, profile=payload.profile,
            base_revision=payload.base_revision, base_entry_id=payload.base_entry_id,
            idempotency_key=payload.idempotency_key,
            decision_ref={"kind": "profile_edit", "thread_id": thread_id or None, "scope": payload.scope})
        if result["status"] == "saved" and mode == "shadow":
            await service.save_profile(user_id=current_user.id, thread_id=thread_id, profile=payload.profile, scope=payload.scope)
        return result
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
    project_id, mode = await _authority_context(session, current_user.id, thread_id)
    if mode != "off":
        _require_cas(payload)
        proposed = await service.list_suggestions(current_user.id, thread_id, status=None)
        selected = next((item for item in proposed if item.get("id") == suggestion_id), None)
        if selected is None:
            return {"status": "not_found", "suggestion": None}
        if selected.get("scope", "thread") != "thread":
            raise HTTPException(422, "跨项目偏好需要在全局画像中明确保存。")
        if not project_id:
            raise HTTPException(422, "会话尚未绑定项目。")
        # Reconstruct the exact base selected by the user, so a retry remains
        # deterministic even when the accepted profile now has another ID.
        base = await structured_memory.get_entry(current_user.id, payload.base_entry_id) if payload.base_entry_id else None
        if base and base["project_id"] != project_id:
            raise HTTPException(404, "画像基础版本不可访问。")
        profile = {**_profile_value(base), str(selected.get("field") or ""): selected.get("value")}
        result = await structured_memory.save_profile(current_user.id, project_id, profile=profile,
            base_revision=payload.base_revision, base_entry_id=payload.base_entry_id, idempotency_key=payload.idempotency_key,
            decision_ref={"kind": "profile_suggestion_apply", "suggestion_id": suggestion_id, "thread_id": thread_id,
                "suggestion": {key: selected.get(key) for key in ("field", "value", "reason", "created_at")}})
        if result["status"] != "saved":
            return {**result, "suggestion": selected}
        if mode == "shadow":
            await service.save_profile(user_id=current_user.id, thread_id=thread_id, profile=profile, scope="thread")
        suggestion = await service.decide_suggestion(user_id=current_user.id, thread_id=thread_id,
            suggestion_id=suggestion_id, action="applied")
        return {**result, "status": "applied", "suggestion": suggestion}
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
    project_id, mode = await _authority_context(session, current_user.id, thread_id)
    if mode != "off":
        _require_cas(payload)
        proposed = await service.list_suggestions(current_user.id, thread_id, status=None)
        selected = next((item for item in proposed if item.get("id") == suggestion_id), None)
        if selected is None:
            return {"status": "not_found", "suggestion": None}
        if not project_id:
            raise HTTPException(422, "会话尚未绑定项目。")
        await structured_memory.save_profile(current_user.id, project_id, profile=None,
            base_revision=payload.base_revision, base_entry_id=payload.base_entry_id, idempotency_key=payload.idempotency_key,
            decision_ref={"kind": "profile_suggestion_ignore", "suggestion_id": suggestion_id, "thread_id": thread_id})
    suggestion = await service.decide_suggestion(
        user_id=current_user.id,
        thread_id=thread_id,
        suggestion_id=suggestion_id,
        action="ignored",
    )
    return {"status": "ignored" if suggestion else "not_found", "suggestion": suggestion}

