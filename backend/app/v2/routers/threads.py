"""Thread and message endpoints for the v2 API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.v2.auth import get_current_user
from app.v2.db import get_session
from app.v2.models import User
from app.v2.repositories.conversation import conversation_repository
from app.v2.schemas import (
    MessageCreate,
    MessageResponse,
    ThreadCreate,
    ThreadResponse,
)

router = APIRouter(prefix="/api/v2/threads", tags=["threads"])


def _thread_dict(thread) -> dict:
    return {
        "id": thread.id,
        "user_id": thread.user_id,
        "title": thread.title,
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
    thread = await conversation_repository.create_thread(
        session,
        user_id=current_user.id,
        title=payload.title,
        metadata=payload.metadata,
    )
    return _thread_dict(thread)


@router.get("", response_model=list[ThreadResponse])
async def list_threads(
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    threads = await conversation_repository.list_threads(
        session,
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


@router.get("/{thread_id}/messages", response_model=list[MessageResponse])
async def list_messages(
    thread_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    thread = await conversation_repository.get_thread(
        session,
        thread_id,
        user_id=current_user.id,
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    messages = await conversation_repository.list_messages(session, thread_id)
    return [_message_dict(message) for message in messages]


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
    message = await conversation_repository.add_message(
        session,
        thread_id=thread_id,
        role="user",
        content=payload.content,
    )
    return _message_dict(message)

