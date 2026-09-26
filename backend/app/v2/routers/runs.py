"""Run lifecycle and event endpoints for the v2 API."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.v2.agent.service import agent_service
from app.v2.db import get_session, session_scope
from app.v2.repositories.conversation import conversation_repository
from app.v2.repositories.events import event_repository
from app.v2.schemas import EventResponse, RunCreate, RunResponse
from app.v2.services.redis_streams import publish

router = APIRouter(prefix="/api/v2", tags=["runs"])


def _run_dict(run) -> dict:
    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "user_id": run.user_id,
        "status": run.status,
        "mode": run.mode,
        "input": run.input_json,
        "output": run.output_json,
        "state": run.state_json,
        "error": run.error,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
    }


def _event_dict(event) -> dict:
    return {
        "id": event.id,
        "run_id": event.run_id,
        "seq": event.seq,
        "type": event.type,
        "event_key": event.event_key,
        "parent_id": event.parent_id,
        "status": event.status,
        "payload": event.payload,
        "created_at": event.created_at,
    }


@router.post(
    "/threads/{thread_id}/runs",
    response_model=RunResponse,
    status_code=202,
)
async def create_run(
    thread_id: str,
    payload: RunCreate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    thread = await conversation_repository.get_thread(session, thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    await conversation_repository.add_message(
        session,
        thread_id=thread_id,
        role="user",
        content=payload.goal,
    )
    run = await conversation_repository.create_run(
        session,
        thread_id=thread_id,
        user_id=thread.user_id,
        goal=payload.goal,
        mode=payload.mode,
    )
    await session.commit()

    if payload.sync:
        await agent_service.initialize()
        if agent_service.run_manager is None:
            raise HTTPException(status_code=503, detail="Agent runtime unavailable")
        try:
            await agent_service.run_manager.execute(run.id)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        async with session_scope() as refreshed:
            loaded = await conversation_repository.get_run(refreshed, run.id)
        if loaded is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return _run_dict(loaded)

    try:
        await publish(settings.agent_run_stream, {"run_id": run.id})
    except Exception as exc:
        await conversation_repository.update_run(
            session,
            run.id,
            status="failed",
            error=f"failed to enqueue run: {exc}",
        )
        await session.commit()
        raise HTTPException(status_code=503, detail="Agent queue is unavailable") from exc
    return _run_dict(run)


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_dict(run)


@router.post("/runs/{run_id}/resume", response_model=RunResponse)
async def resume_run(
    run_id: str,
    payload: dict,
    session: AsyncSession = Depends(get_session),
) -> dict:
    run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    try:
        await agent_service.run_manager.resume(run_id, payload)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    async with session_scope() as refreshed:
        loaded = await conversation_repository.get_run(refreshed, run_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_dict(loaded)


@router.post("/runs/{run_id}/cancel", response_model=RunResponse)
async def cancel_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    await agent_service.run_manager.cancel(run_id)
    async with session_scope() as refreshed:
        loaded = await conversation_repository.get_run(refreshed, run_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_dict(loaded)


@router.post("/runs/{run_id}/retry", response_model=RunResponse)
async def retry_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    try:
        return await agent_service.run_manager.retry(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/runs/{run_id}/events", response_model=list[EventResponse])
async def list_events(
    run_id: str,
    after_seq: int = 0,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    events = await event_repository.list_after(
        session,
        run_id,
        after_seq=max(0, after_seq),
    )
    return [_event_dict(event) for event in events]


@router.get("/runs/{run_id}/events/stream")
async def stream_events(
    request: Request,
    run_id: str,
    after_seq: int = 0,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    if last_event_id and last_event_id.isdigit():
        after_seq = max(after_seq, int(last_event_id))
    async with session_scope() as session:
        run = await conversation_repository.get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    async def generate() -> AsyncIterator[str]:
        cursor = after_seq
        while not await request.is_disconnected():
            async with session_scope() as session:
                events = await event_repository.list_after(
                    session,
                    run_id,
                    after_seq=cursor,
                    limit=100,
                )
                current = await conversation_repository.get_run(session, run_id)
            for event in events:
                cursor = event.seq
                payload = json.dumps(
                    _event_dict(event),
                    ensure_ascii=False,
                    default=str,
                )
                yield f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"
            if current is not None and current.status in {
                "completed",
                "failed",
                "cancelled",
            }:
                payload = json.dumps(_run_dict(current), ensure_ascii=False, default=str)
                yield f"event: run.terminal\ndata: {payload}\n\n"
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
