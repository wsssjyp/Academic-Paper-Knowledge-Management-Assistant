"""Model settings and connectivity endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.v2.agent.llm import build_chat_model
from app.v2.auth import get_current_user
from app.v2.models import User

router = APIRouter(prefix="/api/v2/settings/models", tags=["settings"])

ROLES = ("search", "read", "analyse", "writing", "default")


class ModelTestRequest(BaseModel):
    role: str = Field(default="default")
    prompt: str = Field(default="Reply with the single word: ok", max_length=200)


@router.get("")
async def list_model_profiles(
    current_user: User = Depends(get_current_user),
) -> dict:
    return {
        "base_url": settings.chat_base_url,
        "profiles": {
            role: {
                "model": (
                    settings.chat_model
                    if role == "default"
                    else settings.model_for_role(role)
                ),
                "configured": bool(settings.resolved_chat_api_key),
            }
            for role in ROLES
        },
    }


@router.post("/test")
async def test_model_profile(
    payload: ModelTestRequest,
    current_user: User = Depends(get_current_user),
) -> dict:
    if payload.role not in ROLES:
        raise HTTPException(status_code=422, detail="unknown model role")
    model_name = (
        settings.chat_model
        if payload.role == "default"
        else settings.model_for_role(payload.role)
    )
    model = build_chat_model(model_name)
    try:
        response = await model.ainvoke(payload.prompt)
    except Exception as exc:
        return {
            "ok": False,
            "role": payload.role,
            "model": model_name,
            "error": str(exc),
        }
    return {
        "ok": True,
        "role": payload.role,
        "model": model_name,
        "response": getattr(response, "content", str(response)),
    }

