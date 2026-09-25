"""Thin lifecycle facade over the compiled LangGraph runtime."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from app.v2.agent.events import CompositeEventSink, EventSink
from app.v2.agent.runtime import AgentRuntime
from app.v2.db import session_scope
from app.v2.repositories.conversation import conversation_repository
from app.v2.repositories.events import event_repository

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
                        state={"interrupt": interrupt_payload},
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
                        state={"interrupt": interrupt_payload},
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
            await conversation_repository.update_run(
                session,
                run_id,
                status="completed",
                output=final_answer,
                state={
                    "validation": validation,
                    "receipt_count": len(result.get("receipts", [])),
                    "evidence_count": len(result.get("evidence", [])),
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
    def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
        interrupts = result.get("__interrupt__")
        if not interrupts:
            return None
        first = interrupts[0]
        value = getattr(first, "value", first)
        return value if isinstance(value, dict) else {"value": value}

