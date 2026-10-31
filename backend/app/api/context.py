"""Authenticated conversation context operations; all mutations serialize with Runs."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import settings
from app.db import get_session
from app.models.orm import User, Run, Event
from app.repositories.conversation import conversation_repository
from app.agent.resources import agent_resources
from app.agent.service import agent_service
from app.agent.state import GRAPH_VERSION
from app.api.runs import _run_dict, _event_dict
from app.services.redis_streams import publish

router = APIRouter(prefix="/api/v2/threads/{thread_id}/context", tags=["context"])


class ContextMutation(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)


async def owned_thread(session, thread_id, user_id):
    thread = await conversation_repository.get_thread(session, thread_id, user_id=user_id)
    if thread is None:
        raise HTTPException(404, "Thread not found")
    return thread


def enabled():
    if not settings.context_management_enabled:
        raise HTTPException(409, "Context management is disabled")


async def checkpoint_values(thread_id):
    await agent_resources.initialize()
    saved = await agent_resources.checkpointer.aget_tuple({"configurable": {
        "thread_id": thread_id, "checkpoint_ns": "", "graph_version": GRAPH_VERSION}})
    return saved.checkpoint.get("channel_values", {}) if saved else {}


def public_context(state):
    from app.api.runs import _public_value
    context = state.get("context_state", {})
    result = _public_value({"enabled": True, **{key: context.get(key) for key in
        ("budget", "last_result", "coverage", "recoverable_error", "summary", "usage")},
        "branches": context.get("branches", [])})
    if isinstance(result.get("summary"), dict):
        refs = context.get("source_refs", {})
        result["summary"]["sources"] = [{"message_id": identifier, "reference": refs[identifier]}
            for identifier in result["summary"].get("source_message_ids", []) if identifier in refs]
    return result


@router.get("")
async def get_context(thread_id: str, session: AsyncSession = Depends(get_session),
                      user: User = Depends(get_current_user)):
    await owned_thread(session, thread_id, user.id)
    if not settings.context_management_enabled:
        return {"enabled": False, "branches": []}
    state = await checkpoint_values(thread_id)
    from app.agent.context.history import history_service
    coverage = await history_service.coverage(user.id, thread_id, messages=state.get("messages", []))
    response = public_context(state)
    response["coverage"] = coverage
    rows = list(await session.scalars(select(Event).join(Run, Run.id == Event.run_id).where(
        Run.user_id == user.id, Run.thread_id == thread_id, Event.type.like("context.%")
    ).order_by(Event.id.desc()).limit(100)))
    response["events"] = [_event_dict(row) for row in reversed(rows)]
    return response


@router.post("/compact", status_code=202)
async def compact_context(thread_id: str, payload: ContextMutation,
                          session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)):
    enabled()
    if not settings.accept_new_runs:
        raise HTTPException(503, "Run admission is paused for maintenance")
    await owned_thread(session, thread_id, user.id)
    try:
        run = await conversation_repository.create_run(session, thread_id=thread_id, user_id=user.id,
            goal="整理上下文", kind="context", idempotency_key=payload.idempotency_key,
            input_scope={"execution_kind": "context_compact"})
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    if run.status == "queued":
        try:
            await publish(settings.agent_run_stream, {"run_id": run.id, "kind": "context"})
        except Exception as exc:
            raise HTTPException(503, detail={"message": "Run remains in durable queue", "run_id": run.id}) from exc
    return _run_dict(run)


@router.get("/read")
async def read_context(thread_id: str, reference: str, cursor: str | None = None,
                       session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)):
    enabled()
    await owned_thread(session, thread_id, user.id)
    from app.agent.context.history import history_service
    try:
        return await history_service.read(user.id, thread_id, reference=reference, cursor=cursor)
    except PermissionError as exc:
        raise HTTPException(404, "History source is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/branches/{branch_id}/restore")
async def restore_context_branch(thread_id: str, branch_id: str, payload: ContextMutation,
                                  session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user)):
    enabled()
    thread = await owned_thread(session, thread_id, user.id)
    # Use the same advisory key as Run execution, plus the admission row lock.
    from app.db import lease_engine
    from sqlalchemy import text
    from app.agent.context.integration import restore_branch_state
    key = (f"agent:user-execution:{user.id}" if settings.sandbox_user_enabled else f"conversation:execution:{thread_id}")
    async with lease_engine.connect() as connection:
        acquired = bool((await connection.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": key})).scalar())
        if not acquired:
            raise HTTPException(409, "Conversation is executing")
        try:
            thread = await conversation_repository.get_thread_for_update(session, thread_id)
            if thread.active_run_id:
                raise HTTPException(409, "Resume or finish the active Run before restoring a branch")
            if thread.archived_at:
                raise HTTPException(409, "Archived conversation is read-only")
            await agent_service.initialize()
            runtime = agent_service.runtime
            config = runtime._config(thread_id)
            snapshot = await runtime.graph.aget_state(config)
            if snapshot.next:
                raise HTTPException(409, "Conversation has unfinished graph work")
            context = restore_branch_state(snapshot.values.get("context_state", {}), branch_id, payload.idempotency_key)
            await runtime.graph.aupdate_state(config, {"context_state": context}, as_node="finalize")
            previous = snapshot.values.get("context_state", {})
            if payload.idempotency_key not in previous.get("restore_mutations", {}):
                from app.repositories.events import event_repository
                run_id = snapshot.values.get("control", {}).get("run_id")
                run = await conversation_repository.get_run_for_user(session, run_id, user.id) if run_id else None
                if run and run.thread_id == thread_id:
                    await event_repository.append(session, run.id, "context.branch.restored",
                        {"branch_id": branch_id, "message": "支线已重新纳入主任务上下文。"})
            await session.commit()
            return public_context({"context_state": context})
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            await connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), {"key": key})
