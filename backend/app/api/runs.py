"""Run lifecycle and event endpoints for the API."""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator
from time import monotonic

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.agent.state.definitions import RunTransitionConflict
from app.agent.service import agent_service
from app.auth import get_current_user, get_stream_user
from app.db import get_session, session_scope
from app.models.orm import User, ToolOperation
from sqlalchemy import select
from app.repositories.conversation import conversation_repository
from app.repositories.events import event_repository
from app.schemas import (
    EventResponse,
    ResumeRunRequest,
    RunCreate,
    BudgetRetryRequest,
    RunResponse,
)
from app.services.redis_streams import publish
from app.services.run_event_wakeups import run_event_wakeups

router = APIRouter(prefix="/api/v2", tags=["runs"])

_PUBLIC_STATE_FIELDS = {
    "control", "todo", "final_answer", "evidence", "validation", "receipts",
    "pending_tool_call", "pending_tool_calls", "interrupt", "interrupt_id", "interrupt_type",
    "clarification", "workspace", "subagents", "memory_sync", "delivery", "budget_state",
    "retry_count", "checkpoint_thread_id", "checkpoint_id", "graph_version", "reconcile_reason",
    "error_detail",
}
_PRIVATE_FIELDS = {
    "token", "access_token", "refresh_token", "api_key", "openai_api_key", "secret",
    "password", "password_hash", "authorization", "credentials", "auth_context",
    "runtime_context", "runtime-context", "mcp_internal_secret", "postgres_url",
}


def _public_value(value):
    if isinstance(value, dict):
        return {key: _public_value(item) for key, item in value.items()
            if str(key).lower() not in _PRIVATE_FIELDS
            and not str(key).lower().endswith(("_api_key", "_secret", "_token", "_password"))}
    if isinstance(value, list):
        return [_public_value(item) for item in value]
    return value


def _public_state(state: dict) -> dict:
    return _public_value({key: value for key, value in state.items() if key in _PUBLIC_STATE_FIELDS})


def _run_dict(run) -> dict:
    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "user_id": run.user_id,
        "status": run.status,
        "mode": run.mode,
        "kind": run.kind,
        "delivery_status": run.delivery_status,
        "queue_sequence": run.queue_sequence,
        "user_message_id": run.user_message_id,
        "checkpoint_id": run.checkpoint_id,
        "artifact_id": run.artifact_id,
        "parent_run_id": run.parent_run_id,
        "done": run.done_at is not None,
        "delivered": run.delivered_at is not None,
        "input": run.input_json,
        "output": run.output_json,
        "state": _public_state({**(run.state_json or {}), **({"budget_state": run.state_json["root_budget_state"]} if (run.state_json or {}).get("root_budget_state") else {})}),
        "error": run.error,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "done_at": run.done_at,
        "delivered_at": run.delivered_at,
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
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", min_length=1, max_length=200),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    if not settings.accept_new_runs:
        raise HTTPException(status_code=503, detail="Run admission is paused for maintenance")
    thread = await conversation_repository.get_thread(
        session,
        thread_id,
        user_id=current_user.id,
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    kind = payload.effective_kind()
    project_id = payload.project_id or thread.project_id
    if payload.project_id and thread.project_id and payload.project_id != thread.project_id:
        raise HTTPException(409, "Conversation project cannot be changed")
    if payload.task_type:
        if not project_id:
            raise HTTPException(422, "Workspace task scope requires a bound project")
        if not settings.sandbox_enabled:
            raise HTTPException(503, "Workspace execution is disabled; project files and versions remain available")
        from app.workspaces.service import workspace_service
        await workspace_service.validate_run(current_user.id, project_id)
    elif payload.target_path or payload.target_range or payload.attachment_ids:
        raise HTTPException(422, "Workspace task scope requires task_type")
    if idempotency_key and payload.idempotency_key and idempotency_key != payload.idempotency_key:
        raise HTTPException(409, "Header and body idempotency keys differ")
    scope = payload.model_dump(include={"task_type", "target_path", "target_range", "attachment_ids"})
    if payload.draft_revision is not None:
        if not project_id:
            raise HTTPException(422, "Draft revision requires a bound project")
        scope["draft_revision"] = payload.draft_revision
    scope["research_options"] = payload.research_options.model_dump()
    if payload.budget is not None:
        scope["budget"] = payload.budget.model_dump(exclude_unset=True)
    if project_id:
        scope["project_id"] = project_id
    try:
        run = await conversation_repository.create_run(
            session,
            thread_id=thread_id,
            user_id=current_user.id,
            goal=payload.goal,
            mode=payload.mode,
            kind=kind,
            idempotency_key=idempotency_key or payload.idempotency_key,
            input_scope=scope,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    if run.status != "queued":
        return _run_dict(run)

    if kind == "sync":
        await agent_service.initialize()
        if agent_service.run_manager is None:
            raise HTTPException(status_code=503, detail="Agent runtime unavailable")
        try:
            await agent_service.run_manager.execute(run.id)
        except RunTransitionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        async with session_scope() as refreshed:
            loaded = await conversation_repository.get_run(refreshed, run.id)
        if loaded is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return _run_dict(loaded)

    try:
        await publish(settings.agent_run_stream, {"run_id": run.id, "kind": kind})
    except Exception as exc:
        # The committed queue row remains retryable under the same key.
        raise HTTPException(status_code=503, detail={"message": "Agent queue is unavailable; run remains queued", "run_id": run.id}) from exc
    return _run_dict(run)


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    run = await conversation_repository.get_run_for_user(
        session,
        run_id,
        current_user.id,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_dict(run)


@router.post("/runs/{run_id}/resume", response_model=RunResponse)
async def resume_run(
    run_id: str,
    payload: ResumeRunRequest,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    if not settings.accept_new_runs:
        raise HTTPException(status_code=503, detail="Run execution is paused for maintenance")
    run = await conversation_repository.get_run_for_user(
        session,
        run_id,
        current_user.id,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    resume_payload = payload.model_dump(exclude_none=True)
    if payload.type == "approval" and payload.approved is not None and not payload.decisions:
        resume_payload = {
            "approved": payload.approved,
            "reason": payload.reason,
            "interrupt_id": payload.interrupt_id,
            "checkpoint_id": payload.checkpoint_id,
        }
    try:
        await agent_service.run_manager.resume(run_id, resume_payload, user_id=current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
    current_user: User = Depends(get_current_user),
) -> dict:
    run = await conversation_repository.get_run_for_user(
        session,
        run_id,
        current_user.id,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    try:
        await agent_service.run_manager.cancel(run_id, user_id=current_user.id)
    except RunTransitionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    async with session_scope() as refreshed:
        loaded = await conversation_repository.get_run(refreshed, run_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _run_dict(loaded)


@router.post("/runs/{run_id}/retry", response_model=RunResponse)
async def retry_run(
    run_id: str,
    payload: BudgetRetryRequest | None = None,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> dict:
    if not settings.accept_new_runs:
        raise HTTPException(status_code=503, detail="Run execution is paused for maintenance")
    run = await conversation_repository.get_run_for_user(
        session,
        run_id,
        current_user.id,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    await agent_service.initialize()
    if agent_service.run_manager is None:
        raise HTTPException(status_code=503, detail="Agent runtime unavailable")
    try:
        return await agent_service.run_manager.retry(run_id, budget_update=payload.model_dump(exclude_unset=True) if payload else None)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/runs/{run_id}/tool-operations")
async def list_tool_operations(run_id: str, session: AsyncSession = Depends(get_session),
                               current_user: User = Depends(get_current_user)) -> list[dict]:
    run = await conversation_repository.get_run_for_user(session, run_id, current_user.id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    rows = list(await session.scalars(select(ToolOperation).where(ToolOperation.run_id == run_id,
        ToolOperation.user_id == current_user.id).order_by(ToolOperation.created_at, ToolOperation.id)))
    return [{"id": row.id, "tool_name": row.tool_name, "status": row.status,
        "error": row.error, "business_result_id": row.business_result_id,
        "created_at": row.created_at, "started_at": row.started_at, "finished_at": row.finished_at}
        for row in rows]


@router.get("/tool-operations/{operation_id}")
async def get_tool_operation(operation_id: str, session: AsyncSession = Depends(get_session),
                             current_user: User = Depends(get_current_user)) -> dict:
    row = await session.scalar(select(ToolOperation).where(ToolOperation.id == operation_id,
        ToolOperation.user_id == current_user.id))
    if row is None:
        raise HTTPException(status_code=404, detail="Operation not found")
    return {"id": row.id, "tool_name": row.tool_name, "status": row.status,
        "error": row.error, "business_result_id": row.business_result_id,
        "created_at": row.created_at, "started_at": row.started_at, "finished_at": row.finished_at}


@router.get("/runs/{run_id}/tool-metrics")
async def tool_metrics(run_id: str, session: AsyncSession = Depends(get_session),
                       current_user: User = Depends(get_current_user)) -> dict:
    if await conversation_repository.get_run_for_user(session, run_id, current_user.id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    from collections import Counter
    counts, codes, durations, cursor, source_attempts = Counter(), Counter(), [], 0, 0
    while True:
        events = await event_repository.list_after(session, run_id, after_seq=cursor)
        for event in events:
            if event.type.startswith("tool."):
                counts[event.type] += 1
                payload = event.payload or {}
                code = (payload.get("error_detail") or {}).get("code")
                if code:
                    codes[code] += 1
                if event.type == "tool.finished":
                    if isinstance(payload.get("duration_ms"), (int, float)):
                        durations.append(payload["duration_ms"])
                    source_attempts += sum((payload.get("output", {}).get("source_attempts") or {}).values())
        if not events or len(events) < 500:
            break
        cursor = events[-1].seq
    return {"events": counts, "error_codes": codes, "transport_attempts": counts["tool.attempt"],
        "source_attempts": source_attempts, "retries": counts["tool.retry"],
        "completed_duration_ms": sum(durations)}


@router.get("/runs/{run_id}/events", response_model=list[EventResponse])
async def list_events(
    run_id: str,
    after_seq: int = 0,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    run = await conversation_repository.get_run_for_user(
        session,
        run_id,
        current_user.id,
    )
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
    current_user: User = Depends(get_stream_user),
) -> StreamingResponse:
    if last_event_id and last_event_id.isdigit():
        after_seq = max(after_seq, int(last_event_id))
    async with session_scope() as session:
        run = await conversation_repository.get_run_for_user(
            session,
            run_id,
            current_user.id,
        )
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    async def generate() -> AsyncIterator[str]:
        with run_event_wakeups.watch(run_id) as changed:
            async for frame in read_events(changed):
                yield frame

    async def read_events(changed: asyncio.Event) -> AsyncIterator[str]:
        cursor = after_seq
        poll_interval = 0.5
        next_heartbeat = monotonic() + 15
        while not await request.is_disconnected():
            # Clear before reading: a commit during the reads schedules another pass.
            changed.clear()
            async with session_scope() as session:
                # Read status first so a visible terminal commit's events are also visible.
                current = await conversation_repository.get_run(session, run_id)
                events = await event_repository.list_after(
                    session,
                    run_id,
                    after_seq=cursor,
                    limit=100,
                )
            for event in events:
                cursor = event.seq
                payload = json.dumps(
                    _event_dict(event),
                    ensure_ascii=False,
                    default=str,
                )
                yield f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"
            # A terminal Run may still have multiple pages of persisted deltas.
            # Drain every page before emitting terminal and closing the stream.
            if len(events) >= 100:
                continue
            if current is not None and (
                current.status in {"failed", "cancelled", "interrupted"}
                or (current.status == "completed" and current.delivery_status == "delivered")
            ):
                payload = json.dumps(_run_dict(current), ensure_ascii=False, default=str)
                yield f"event: run.terminal\ndata: {payload}\n\n"
                return
            if events:
                # Keep active answer streaming responsive. Spread idle subscribers
                # out so they do not all query the pool at the same instant.
                poll_interval = 0.5
                next_heartbeat = monotonic() + 15
            elif monotonic() >= next_heartbeat:
                yield ": heartbeat\n\n"
                next_heartbeat = monotonic() + 15
            if run_event_wakeups.running:
                interval = 15.0 if run_event_wakeups.ready.is_set() else poll_interval
                try:
                    await asyncio.wait_for(changed.wait(), interval * random.uniform(0.8, 1.0))
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(poll_interval * random.uniform(0.8, 1.0))
            if not events:
                poll_interval = min(poll_interval * 2, 4.0)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
