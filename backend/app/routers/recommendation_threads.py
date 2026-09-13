"""Recommendation thread and message API."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response, status

from app.models.conversation import (
    MessageCreateRequest,
    RecommendationTurnResponse,
    ThreadCreateRequest,
    ThreadDetailResponse,
    ThreadRecord,
    ThreadUpdateRequest,
)
from app.models.profile import ProfileFieldsPatch
from app.services.conversation_store import conversation_store
from app.services.recommendation_workflow import (
    MessageNotFoundError,
    ThreadNotFoundError,
    run_turn,
)

router = APIRouter(
    prefix="/api/recommendation-threads",
    tags=["recommendation-threads"],
)


def _get_thread_or_404(thread_id: str) -> ThreadRecord:
    thread = conversation_store.get_thread(thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Recommendation thread not found.")
    return thread


@router.get("", response_model=list[ThreadRecord])
async def list_threads() -> list[ThreadRecord]:
    """List recommendation threads by most recently updated."""
    return conversation_store.list_threads()


@router.post(
    "",
    response_model=ThreadRecord,
    status_code=status.HTTP_201_CREATED,
)
async def create_thread(request: ThreadCreateRequest) -> ThreadRecord:
    """Create a recommendation thread."""
    return conversation_store.create_thread(request)


@router.get("/{thread_id}", response_model=ThreadDetailResponse)
async def get_thread(thread_id: str) -> ThreadDetailResponse:
    """Return one thread and its full chronological message history."""
    thread = _get_thread_or_404(thread_id)
    messages = conversation_store.list_recent_messages(thread_id)
    return ThreadDetailResponse(thread=thread, messages=messages)


@router.patch("/{thread_id}", response_model=ThreadRecord)
async def update_thread(
    thread_id: str,
    request: ThreadUpdateRequest,
) -> ThreadRecord:
    """Update thread metadata or local profile."""
    updated = conversation_store.update_thread(thread_id, request)
    if updated is None:
        raise HTTPException(status_code=404, detail="Recommendation thread not found.")
    return updated


@router.delete(
    "/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_thread(thread_id: str) -> Response:
    """Delete a thread and its messages."""
    if not conversation_store.delete_thread(thread_id):
        raise HTTPException(status_code=404, detail="Recommendation thread not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{thread_id}/profile", response_model=ThreadRecord)
async def update_thread_profile(
    thread_id: str,
    request: ProfileFieldsPatch,
) -> ThreadRecord:
    """Patch only the thread-local research profile."""
    updated = conversation_store.update_thread(
        thread_id,
        ThreadUpdateRequest(thread_profile=request),
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Recommendation thread not found.")
    return updated


@router.post("/{thread_id}/messages", response_model=RecommendationTurnResponse)
async def create_message(
    thread_id: str,
    request: MessageCreateRequest,
) -> RecommendationTurnResponse:
    """Run one recommendation turn or retry a failed turn."""
    try:
        return await run_turn(thread_id, request, store=conversation_store)
    except MessageNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThreadNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
