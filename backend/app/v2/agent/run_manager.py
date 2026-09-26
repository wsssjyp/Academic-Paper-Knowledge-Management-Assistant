"""Thin lifecycle facade over the compiled LangGraph runtime."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from app.config import settings
from app.v2.agent.events import CompositeEventSink, EventSink
from app.v2.agent.runtime import AgentRuntime
from app.v2.db import session_scope
from app.v2.repositories.conversation import conversation_repository
from app.v2.repositories.events import event_repository
from app.v2.services.redis_streams import publish

logger = logging.getLogger(__name__)


class DatabaseEventSink:
    """Persist runtime events before forwarding them to an optional sink."""

    def __init__(self, run_id: str, downstream: EventSink | None = None) -> None:
        self.run_id = run_id
        self.downstream = downstream

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        try:
            async with session_scope() as session:
                await event_repository.append(
                    session,
                    self.run_id,
                    event_type,
                    payload,
                    event_key=(
                        str(payload.get("event_key"))
                        if payload.get("event_key")
                        else None
                    ),
                    parent_id=(
                        str(payload.get("parent_id"))
                        if payload.get("parent_id")
                        else None
                    ),
                    status=(
                        str(payload.get("status"))
                        if payload.get("status")
                        else None
                    ),
                )
        except Exception:
            logger.exception("failed to persist run event")
        if self.downstream is not None:
            await self.downstream.emit(event_type, payload)


class RunManager:
    """Create, execute, resume, and cancel v2 runs."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    async def execute(self, run_id: str) -> dict[str, Any]:
        try:
            async with session_scope() as session:
                run = await conversation_repository.get_run(session, run_id)
                if run is None:
                    raise ValueError(f"run not found: {run_id}")
                thread = await conversation_repository.get_thread(
                    session,
                    run.thread_id,
                )
                if thread is None:
                    raise ValueError(f"thread not found: {run.thread_id}")
                messages = await conversation_repository.list_messages(
                    session,
                    run.thread_id,
                    limit=40,
                )
                goal = str(run.input_json.get("goal", ""))
                history: list[AnyMessage] = [
                    HumanMessage(content=message.content)
                    if message.role == "user"
                    else AIMessage(content=message.content)
                    for message in messages
                    if message.content
                ]
                await conversation_repository.update_run(
                    session,
                    run_id,
                    status="running",
                    state={**run.state_json, "checkpoint_thread_id": run_id},
                )

            sink = DatabaseEventSink(run_id)
            runtime_events = CompositeEventSink(sink)
            self.runtime.events = runtime_events
            result = await self.runtime.invoke(
                run_id=run_id,
                thread_id=run.thread_id,
                user_id=run.user_id,
                goal=goal,
                mode=run.mode,
                history=history,
            )
            interrupt_payload = self._interrupt_payload(result)
            if interrupt_payload is not None:
                async with session_scope() as session:
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        status="waiting_for_approval",
                        state={
                            **dict(run.state_json or {}),
                            "interrupt": interrupt_payload,
                        },
                    )
                await sink.emit("run.interrupted", interrupt_payload)
                return result

            await self._complete(run_id, run.thread_id, result)
            return result
        except Exception as exc:
            logger.exception("run execution failed run_id=%s", run_id)
            async with session_scope() as session:
                await conversation_repository.update_run(
                    session,
                    run_id,
                    status="failed",
                    error=str(exc),
                )
            raise

    async def retry(self, run_id: str) -> dict[str, Any]:
        """Reset a failed/interrupted run and enqueue it against its checkpoint thread."""
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None:
                raise ValueError(f"run not found: {run_id}")
            if run.status not in {"failed", "interrupted", "cancelled"}:
                raise ValueError(f"run status is not retryable: {run.status}")
            retry_count = int((run.state_json or {}).get("retry_count", 0)) + 1
            updated = await conversation_repository.update_run(
                session,
                run_id,
                status="queued",
                error=None,
                state={
                    **dict(run.state_json or {}),
                    "retry_count": retry_count,
                    "checkpoint_thread_id": run_id,
                },
            )
            if updated is None:
                raise RuntimeError("failed to reset run for retry")
            await event_repository.append(
                session,
                run_id,
                "run.retry_requested",
                {
                    "event_key": f"{run_id}:retry",
                    "status": "queued",
                    "retry_count": retry_count,
                },
                event_key=f"{run_id}:retry",
                status="queued",
            )
            result = self._run_dict(updated)
        await publish(settings.agent_run_stream, {"run_id": run_id})
        return result

    async def reconcile_stale_runs(
        self,
        *,
        older_than_seconds: int = 3600,
    ) -> dict[str, int]:
        """Recover runs left behind by a process restart."""
        reconciled = 0
        requeued = 0
        async with session_scope() as session:
            stale_runs = await conversation_repository.list_stale_runs(
                session,
                older_than_seconds=older_than_seconds,
            )
        for run in stale_runs:
            if run.status == "queued":
                try:
                    await publish(settings.agent_run_stream, {"run_id": run.id})
                    requeued += 1
                except Exception:
                    logger.exception("failed to requeue stale run %s", run.id)
                continue
            async with session_scope() as session:
                await conversation_repository.update_run(
                    session,
                    run.id,
                    status="interrupted",
                    state={
                        **dict(run.state_json or {}),
                        "reconciled_at": run.updated_at.isoformat(),
                        "reconcile_reason": "process_restarted",
                    },
                )
            sink = DatabaseEventSink(run.id)
            await sink.emit(
                "run.interrupted",
                {
                    "event_key": f"{run.id}:reconciled",
                    "status": "interrupted",
                    "reason": "process_restarted",
                },
            )
            reconciled += 1
        return {"reconciled": reconciled, "requeued": requeued}

    async def resume(self, run_id: str, resume: Any) -> dict[str, Any]:
        try:
            result = await self.runtime.resume(run_id=run_id, resume=resume)
            interrupt_payload = self._interrupt_payload(result)
            async with session_scope() as session:
                run = await conversation_repository.get_run(session, run_id)
                if run is None:
                    raise ValueError(f"run not found: {run_id}")
                if interrupt_payload is not None:
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        status="waiting_for_approval",
                        state={
                            **dict(run.state_json or {}),
                            "interrupt": interrupt_payload,
                        },
                    )
                else:
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        status="running",
                    )
            if interrupt_payload is None:
                async with session_scope() as session:
                    run = await conversation_repository.get_run(session, run_id)
                if run is not None:
                    await self._complete(run_id, run.thread_id, result)
            return result
        except Exception as exc:
            logger.exception("run resume failed run_id=%s", run_id)
            async with session_scope() as session:
                await conversation_repository.update_run(
                    session,
                    run_id,
                    status="failed",
                    error=str(exc),
                )
            raise

    async def cancel(self, run_id: str) -> None:
        await self.runtime.request_cancel(run_id)
        async with session_scope() as session:
            await conversation_repository.update_run(
                session,
                run_id,
                status="cancelled",
            )

    async def _complete(
        self,
        run_id: str,
        thread_id: str,
        result: dict[str, Any],
    ) -> None:
        final_answer = result.get("final_answer") or {"summary": "任务已完成。"}
        validation = result.get("validation") or {}
        async with session_scope() as session:
            current = await conversation_repository.get_run(session, run_id)
            await conversation_repository.update_run(
                session,
                run_id,
                status="completed",
                output=final_answer,
                state={
                    **dict(current.state_json if current is not None else {}),
                    "validation": validation,
                    "receipt_count": len(result.get("receipts", [])),
                    "evidence_count": len(result.get("evidence", [])),
                    "checkpoint_thread_id": run_id,
                },
            )
            await conversation_repository.add_message(
                session,
                thread_id=thread_id,
                role="assistant",
                content=str(final_answer.get("summary", "")),
                metadata={
                    "run_id": run_id,
                    "claims": final_answer.get("claims", []),
                    "citations": final_answer.get("citations", []),
                    "validation": validation,
                },
            )

    @staticmethod
    def _run_dict(run: Any) -> dict[str, Any]:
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

    @staticmethod
    def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
        interrupts = result.get("__interrupt__")
        if not interrupts:
            return None
        first = interrupts[0]
        value = getattr(first, "value", first)
        return value if isinstance(value, dict) else {"value": value}

