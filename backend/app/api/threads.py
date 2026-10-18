"""Thread and message endpoints for the API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.db import get_session
from app.agent.state.definitions import GRAPH_VERSION
from app.models.orm import User
from app.agent.resources import agent_resources
if TYPE_CHECKING:
    from app.agent.memory.history import HistoryReader
from app.repositories.conversation import conversation_repository
from app.schemas import (
    MessageCreate,
    MessageResponse,
    ThreadCreate,
    ThreadResponse,
    ThreadUpdate,
)

router = APIRouter(prefix="/api/v2/threads", tags=["threads"])


@router.delete("/{thread_id}", status_code=204)
async def delete_thread(thread_id: str,
                        session: AsyncSession = Depends(get_session),
                        current_user: User = Depends(get_current_user)) -> Response:
    try:
        await conversation_repository.delete_thread(session, thread_id, user_id=current_user.id)
    except ValueError as exc:
        raise HTTPException(404 if str(exc) == "Thread not found" else 409, str(exc)) from exc
    return Response(status_code=204)


def _thread_dict(thread) -> dict:
    return {
        "id": thread.id,
        "user_id": thread.user_id,
        "title": thread.title,
        "project_id": thread.project_id,
        "graph_version": thread.graph_version,
        "active_run_id": thread.active_run_id,
        "archived_at": thread.archived_at,
        "metadata": thread.metadata_json,
        "created_at": thread.created_at,
        "updated_at": thread.updated_at,
    }


def _message_dict(message) -> dict:
    return {
        "id": message.id,
        "thread_id": message.thread_id,
        "role": message.role,
        "content": message.content,
        "metadata": message.metadata_json,
        "created_at": message.created_at,
    }


@router.post("", response_model=ThreadResponse, status_code=201)
async def create_thread(
    payload: ThreadCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    if not payload.project_id:
        raise HTTPException(422, "A project is required for a new conversation")
    try:
        thread = await conversation_repository.create_thread(
            session,
            user_id=current_user.id,
            title=payload.title,
            metadata=payload.metadata,
            project_id=payload.project_id,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return _thread_dict(thread)


@router.get("", response_model=list[ThreadResponse])
async def list_threads(
    archived: bool = False,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    threads = await conversation_repository.list_threads(
        session,
        archived=archived,
        user_id=current_user.id,
    )
    return [_thread_dict(thread) for thread in threads]


@router.get("/{thread_id}", response_model=ThreadResponse)
async def get_thread(
    thread_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    thread = await conversation_repository.get_thread(
        session,
        thread_id,
        user_id=current_user.id,
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    return _thread_dict(thread)


async def _history_reader(thread) -> HistoryReader:
    if thread.graph_version != GRAPH_VERSION:
        raise HTTPException(409, "Legacy conversation requires maintenance cleanup")
    from app.agent.memory.history import HistoryReader
    try:
        await agent_resources.initialize()
    except Exception as exc:
        raise HTTPException(503, "Persistent conversation history unavailable") from exc
    return HistoryReader(agent_resources.checkpointer, store=agent_resources.store)


@router.get("/{thread_id}/messages")
async def list_messages(
    thread_id: str,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    latest: bool = False,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    thread = await conversation_repository.get_thread(
        session,
        thread_id,
        user_id=current_user.id,
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    reader = await _history_reader(thread)
    try:
        return await reader.page(thread_id, graph_version=thread.graph_version, cursor=cursor, limit=limit, latest=latest)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{thread_id}/state")
async def thread_state(
    thread_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    thread = await conversation_repository.get_thread(session, thread_id, user_id=current_user.id)
    if thread is None:
        raise HTTPException(404, "Thread not found")
    reader = await _history_reader(thread)
    projection = await reader.state(thread_id, graph_version=thread.graph_version)
    projection["checkpoint_delivery"] = projection.get("delivery", {})
    runs = await conversation_repository.list_runs(session, thread_id)
    from app.api.runs import _run_dict
    projection.update({
        "thread_id": thread.id,
        "project_id": thread.project_id,
        "graph_version": thread.graph_version,
        "active_run": next((_run_dict(run) for run in runs if run.id == thread.active_run_id), None),
        "queue": [_run_dict(run) for run in sorted(runs, key=lambda run: run.queue_sequence) if run.status == "queued"],
        "delivery": [_run_dict(run) for run in runs if run.status == "completed" and run.delivery_status != "delivered"],
    })
    return projection


@router.post(
    "/{thread_id}/messages",
    response_model=MessageResponse,
    status_code=201,
)
async def add_message(
    thread_id: str,
    payload: MessageCreate,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    thread = await conversation_repository.get_thread(
        session,
        thread_id,
        user_id=current_user.id,
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    raise HTTPException(410, "Independent history writes are disabled; submit a run instead")



@router.patch("/{thread_id}", response_model=ThreadResponse)
async def update_thread(thread_id: str, payload: ThreadUpdate,
                        session: AsyncSession = Depends(get_session),
                        current_user: User = Depends(get_current_user)) -> dict:
    try:
        thread = await conversation_repository.update_thread(session, thread_id,
            user_id=current_user.id, title=payload.title, archived=payload.archived)
    except ValueError as exc:
        raise HTTPException(404 if str(exc) == "Thread not found" else 409, str(exc)) from exc
    return _thread_dict(thread)
