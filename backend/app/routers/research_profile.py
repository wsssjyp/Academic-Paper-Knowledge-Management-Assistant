"""Global research profile and profile suggestion API."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models.profile import (
    ProfileFieldsPatch,
    ProfileSuggestion,
    ResearchProfile,
)
from app.services.conversation_store import conversation_store

router = APIRouter(prefix="/api/research-profile", tags=["research-profile"])


@router.get("", response_model=ResearchProfile)
async def get_profile() -> ResearchProfile:
    """Return the singleton global research profile."""
    return conversation_store.get_profile()


@router.patch("", response_model=ResearchProfile)
async def update_profile(request: ProfileFieldsPatch) -> ResearchProfile:
    """Update manually managed profile fields."""
    return conversation_store.update_profile(request)


@router.post("/reset", response_model=ResearchProfile)
async def reset_profile() -> ResearchProfile:
    """Reset the global research profile."""
    return conversation_store.reset_profile()


@router.get("/suggestions", response_model=list[ProfileSuggestion])
async def list_suggestions(
    suggestion_status: str | None = Query(default="pending", alias="status"),
) -> list[ProfileSuggestion]:
    """List profile suggestions, pending by default."""
    if suggestion_status not in {"pending", "applied", "ignored"}:
        raise HTTPException(status_code=422, detail="Invalid suggestion status.")
    return conversation_store.list_profile_suggestions(status=suggestion_status)


@router.post(
    "/suggestions/{suggestion_id}/apply",
    response_model=ProfileSuggestion,
)
async def apply_suggestion(suggestion_id: str) -> ProfileSuggestion:
    """Apply a pending suggestion without overwriting manual fields."""
    try:
        suggestion = conversation_store.apply_suggestion(suggestion_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Profile suggestion not found.")
    return suggestion


@router.post(
    "/suggestions/{suggestion_id}/ignore",
    response_model=ProfileSuggestion,
)
async def ignore_suggestion(suggestion_id: str) -> ProfileSuggestion:
    """Mark a profile suggestion as ignored."""
    suggestion = conversation_store.ignore_suggestion(suggestion_id)
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Profile suggestion not found.")
    return suggestion
