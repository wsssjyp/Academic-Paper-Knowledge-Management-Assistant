"""Thin lifecycle facade over the compiled LangGraph runtime."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from app.config import settings
from app.agent.events import EventSink
from app.agent.runtime.core import AgentRuntime
from app.models.orm import Artifact
from app.db import session_scope
from app.repositories.artifacts import artifact_repository
from app.repositories.conversation import conversation_repository
from app.repositories.events import event_repository
from app.services.redis_streams import publish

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
    """Create, execute, resume, and cancel runs."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime
        self._runtimes: dict[str, AgentRuntime] = {}
        self._active_tasks: dict[str, asyncio.Task] = {}

    def _runtime_for(self, run_id: str) -> AgentRuntime:
        """Each run owns its sink and governance; credentials never use global state."""
        if run_id not in self._runtimes:
            self._runtimes[run_id] = AgentRuntime(model=self.runtime.model,
                tools=self.runtime.tools, events=DatabaseEventSink(run_id),
                checkpointer=self.runtime.checkpointer, store=self.runtime.store,
                middleware=self.runtime.middleware, allowed_tools=self.runtime.allowed_tools)
        return self._runtimes[run_id]

    async def execute(self, run_id: str) -> dict[str, Any]:
        try:
            async with session_scope() as session:
                run = await conversation_repository.get_run_for_update(session, run_id)
                if run is None:
                    raise ValueError(f"run not found: {run_id}")
                if run.status != "queued" or (run.state_json or {}).get("mcp_cutover_requires_restart"):
                    return {"control": {"status": run.status}, "final_answer": run.output_json}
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
            runtime = self._runtime_for(run_id)
            result = await self._invoke_task(run_id, runtime.invoke(
                run_id=run_id,
                thread_id=run.thread_id,
                user_id=run.user_id,
                goal=goal,
                mode=run.mode,
                history=history,
                **({key: run.input_json.get(key) for key in ("project_id", "task_type", "target_path", "target_range", "attachment_ids")} if run.input_json.get("project_id") else {}),
            ))
            if result.get("_workspace_cancelled"):
                return result
            interrupt_payload = self._interrupt_payload(result)
            if interrupt_payload is not None:
                interrupt_status = self._interrupt_status(interrupt_payload)
                async with session_scope() as session:
                    current = await conversation_repository.get_run_for_update(session, run_id)
                    if current is None or current.status == "cancelled":
                        return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        status=interrupt_status,
                        state={
                            **dict(run.state_json or {}),
                            "interrupt": interrupt_payload,
                            "interrupt_type": interrupt_payload.get("type"),
                        },
                    )
                await sink.emit("run.interrupted", interrupt_payload)
                return result

            await self._complete(run_id, run.thread_id, result)
            return result
        except Exception as exc:
            logger.exception("run execution failed run_id=%s", run_id)
            async with session_scope() as session:
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status != "cancelled":
                    await conversation_repository.update_run(session, run_id, status="failed", error=str(exc))
            raise

        finally:
            self._runtimes.pop(run_id, None)
            self._active_tasks.pop(run_id, None)

    async def _invoke_task(self, run_id: str, coroutine) -> dict[str, Any]:
        # Cancel the individual Run, never the Redis consumer or API server task.
        task = asyncio.create_task(coroutine, name=f"agent-run-{run_id}")
        self._active_tasks[run_id] = task
        try:
            return await task
        except asyncio.CancelledError:
            async with session_scope() as session:
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status == "cancelled":
                    return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                if current is not None and current.status not in {"completed", "failed"}:
                    await conversation_repository.update_run(session, run_id, status="interrupted", error="Execution stopped; workspace commands will not be replayed")
                if current is not None and current.input_json.get("project_id") and not asyncio.current_task().cancelling():
                    return {"_workspace_cancelled": True, "control": {"status": "interrupted"}}
            raise
        finally:
            self._active_tasks.pop(run_id, None)

    async def retry(self, run_id: str) -> dict[str, Any]:
        """Reset a failed/interrupted run and enqueue it against its checkpoint thread."""
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None:
                raise ValueError(f"run not found: {run_id}")
            if run.status not in {"failed", "interrupted", "cancelled"}:
                raise ValueError(f"run status is not retryable: {run.status}")
            if run.input_json.get("project_id"):
                raise ValueError("Start a new workspace task; commands are never automatically replayed")
            if (run.state_json or {}).get("mcp_cutover_requires_restart"):
                raise ValueError("Start a new run after MCP migration")
            if "reconciliation" in (run.error or ""):
                raise ValueError("Resolve the unknown tool outcome before retrying this run")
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

    async def resume(self, run_id: str, resume: Any, *, user_id: str | None = None) -> dict[str, Any]:
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None or (run.state_json or {}).get("mcp_cutover_requires_restart"):
                raise ValueError("Start a new run after MCP migration")
            if user_id is None or run.user_id != user_id:
                raise ValueError("Run ownership is invalid")
            if run.status not in {"waiting_for_approval", "waiting_for_input"}:
                raise ValueError("Run is not waiting for input")
            interrupt_value = (run.state_json or {}).get("interrupt", {})
        if interrupt_value.get("type") == "workspace_authorization":
            if resume.get("type") != "workspace_authorization" or not isinstance(resume.get("approved"), bool):
                raise ValueError("A workspace task authorization decision is required")
            from app.workspaces.service import workspace_service
            async with session_scope() as session:
                locked = await conversation_repository.get_run_for_update(session, run_id)
                if locked is None or locked.user_id != user_id or locked.status != "waiting_for_approval":
                    raise ValueError("Run is no longer waiting for workspace authorization")
                await workspace_service.approve_task(user_id, run_id, resume["approved"], session=session)
                await conversation_repository.update_run(session, run_id, status="running")
        elif run.status == "waiting_for_approval":
            pending = interrupt_value.get("tool_calls", [])
            expected = {str(item["tool_call_id"]) for item in pending}
            decisions = {str(item["tool_call_id"]): str(item["action"])
                         for item in resume.get("decisions", [])}
            if "approved" in resume:
                decisions = {identifier: "approve" if resume["approved"] else "reject" for identifier in expected}
            if set(decisions) != expected or not expected or any(v not in {"approve", "reject"} for v in decisions.values()):
                raise ValueError("Decisions must match every pending approval")
            from app.repositories.tool_operations import decide_approvals
            await decide_approvals(run_id, decisions, user_id)
        else:
            if resume.get("type") != "information_request" or not resume.get("information"):
                raise ValueError("Information is required for this interruption")
            async with session_scope() as session:
                locked = await conversation_repository.get_run_for_update(session, run_id)
                if locked is None or locked.status != "waiting_for_input":
                    raise ValueError("Run is no longer waiting for input")
                await conversation_repository.update_run(session, run_id, status="running")
        try:
            result = await self._invoke_task(run_id, self._runtime_for(run_id).resume(run_id=run_id, resume=resume))
            if result.get("_workspace_cancelled"):
                return result
            interrupt_payload = self._interrupt_payload(result)
            async with session_scope() as session:
                run = await conversation_repository.get_run_for_update(session, run_id)
                if run is None:
                    raise ValueError(f"run not found: {run_id}")
                if run.status == "cancelled":
                    return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                if interrupt_payload is not None:
                    interrupt_status = self._interrupt_status(interrupt_payload)
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        status=interrupt_status,
                        state={
                            **dict(run.state_json or {}),
                            "interrupt": interrupt_payload,
                            "interrupt_type": interrupt_payload.get("type"),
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
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status != "cancelled":
                    await conversation_repository.update_run(session, run_id, status="failed", error=str(exc))
            raise

        finally:
            self._runtimes.pop(run_id, None)
            self._active_tasks.pop(run_id, None)

    async def cancel(self, run_id: str) -> None:
        async with session_scope() as session:
            run = await conversation_repository.get_run_for_update(session, run_id)
            if run is None or run.status in {"completed", "failed", "cancelled"}:
                return
            workspace_task = bool(run.input_json.get("project_id"))
            await conversation_repository.update_run(session, run_id, status="cancelled")
        task = self._active_tasks.get(run_id)
        if workspace_task and task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        elif not workspace_task:
            await self._runtime_for(run_id).request_cancel(run_id)

    async def _complete(
        self,
        run_id: str,
        thread_id: str,
        result: dict[str, Any],
    ) -> None:
        final_answer = result.get("final_answer") or {"summary": "任务已完成。"}
        validation = result.get("validation") or {}
        artifact_id: str | None = None
        output: dict[str, Any] = dict(final_answer)
        # Preserve generated products even when the model omits them from JSON.
        artifacts = list(output.get("artifacts", []))
        candidates = list(output.get("candidate_versions", []))
        missing_facts = list(output.get("missing_facts", []))
        for receipt in result.get("receipts", []):
            body = receipt.get("output", {})
            artifacts.extend(body.get("artifacts", []))
            missing_facts.extend(body.get("missing_facts", []))
            if body.get("candidate_version"):
                candidates.append(body["candidate_version"])
                missing_facts.extend(body["candidate_version"].get("missing_facts", []))
        output["artifacts"] = list({item.get("artifact_id", item.get("id")): item for item in artifacts}.values())
        output["candidate_versions"] = list({item.get("id"): item for item in candidates}.values())
        output["missing_facts"] = list(dict.fromkeys(missing_facts))
        serialized = json.dumps(
            final_answer,
            ensure_ascii=False,
            default=str,
            sort_keys=True,
        )
        async with session_scope() as session:
            current = await conversation_repository.get_run_for_update(session, run_id)
            if current is None:
                return
            if current.status == "cancelled":
                return
            artifact_id = current.artifact_id
            if (
                artifact_id is None
                and settings.artifact_inline_max_chars > 0
                and len(serialized) > settings.artifact_inline_max_chars
            ):
                artifact = await self._write_artifact(
                    session,
                    run_id=run_id,
                    thread_id=thread_id,
                    user_id=current.user_id,
                    content=serialized,
                )
                artifact_id = artifact.id
                output = {
                    "summary": str(final_answer.get("summary", "")),
                    "artifact_id": artifact_id,
                    "artifacts": output.get("artifacts", []),
                    "candidate_versions": output.get("candidate_versions", []),
                    "missing_facts": output.get("missing_facts", []),
                }
            now = datetime.now(timezone.utc)
            await conversation_repository.update_run(
                session,
                run_id,
                status="completed",
                output=output,
                state={
                    **dict(current.state_json if current is not None else {}),
                    "validation": validation,
                    "receipt_count": len(result.get("receipts", [])),
                    "evidence_count": len(result.get("evidence", [])),
                    "checkpoint_thread_id": run_id,
                    "done": True,
                    "delivered": False,
                },
                delivery_status="pending",
                artifact_id=artifact_id,
                done_at=now,
            )
        await self._emit_run_event(
            run_id,
            "run.done",
            {
                "event_key": f"{run_id}:done",
                "status": "completed",
                "run_id": run_id,
                "artifact_id": artifact_id,
                "delivered": False,
            },
        )
        await self._deliver(run_id)

    async def _write_artifact(
        self,
        session,
        *,
        run_id: str,
        thread_id: str,
        user_id: str,
        content: str,
    ) -> Artifact:
        settings.artifact_path.mkdir(parents=True, exist_ok=True)
        path = settings.artifact_path / f"{run_id}.json"
        await asyncio.to_thread(path.write_text, content, "utf-8")
        expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=max(0, settings.artifact_ttl_seconds)
        )
        return await artifact_repository.create(
            session,
            thread_id=thread_id,
            run_id=run_id,
            user_id=user_id,
            path=str(path),
            kind="report",
            mime_type="application/json",
            size_bytes=path.stat().st_size,
            expires_at=expires_at,
        )

    async def mark_done(
        self,
        run_id: str,
        *,
        output: dict[str, Any] | None = None,
        artifact_id: str | None = None,
    ) -> None:
        """Mark remote execution finished without yet publishing to the thread."""
        async with session_scope() as session:
            current = await conversation_repository.get_run(session, run_id)
            if current is None:
                return
            await conversation_repository.update_run(
                session,
                run_id,
                status="completed",
                output=output if output is not None else current.output_json,
                artifact_id=artifact_id or current.artifact_id,
                delivery_status="pending",
                done_at=datetime.now(timezone.utc),
                state={
                    **dict(current.state_json or {}),
                    "done": True,
                    "delivered": False,
                },
            )

    async def mark_delivered(self, run_id: str) -> bool:
        """Mark the final thread projection delivered exactly once."""
        async with session_scope() as session:
            run = await conversation_repository.get_run_for_update(session, run_id)
            if run is None:
                return False
            if run.delivered_at is not None or run.delivery_status == "delivered":
                return False
            if await conversation_repository.get_message(session, run_id) is None:
                await conversation_repository.add_message(
                    session,
                    thread_id=run.thread_id,
                    role="assistant",
                    content=str((run.output_json or {}).get("summary", "")),
                    metadata={
                        "run_id": run_id,
                        "artifact_id": run.artifact_id,
                        "canonical_source": "langgraph",
                        "projection": True,
                    },
                    message_id=run_id,
                )
            await conversation_repository.update_run(
                session,
                run_id,
                status="completed",
                delivery_status="delivered",
                delivered_at=datetime.now(timezone.utc),
                state={
                    **dict(run.state_json or {}),
                    "done": True,
                    "delivered": True,
                },
            )
            return True

    async def deliver_pending(self, *, limit: int = 100) -> int:
        """Deliver completed async runs whose parent thread is no longer busy."""
        delivered = 0
        async with session_scope() as session:
            candidates = await conversation_repository.list_undelivered_runs(
                session,
                limit=limit,
            )
        for run in candidates:
            if await self._deliver(run.id):
                delivered += 1
        return delivered

    async def cleanup_expired_artifacts(self) -> int:
        """Delete expired artifact metadata and files."""
        async with session_scope() as session:
            expired = await artifact_repository.delete_expired(session)
        for artifact in expired:
            path = Path(artifact.path)
            await asyncio.to_thread(path.unlink, missing_ok=True)
        return len(expired)

    async def _deliver(self, run_id: str) -> bool:
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None or run.status != "completed":
                return False
            active_runs = await conversation_repository.list_runs(
                session,
                run.thread_id,
            )
            busy = any(
                item.id != run_id
                and item.status
                in {
                    "queued",
                    "running",
                    "waiting_for_approval",
                    "waiting_for_input",
                }
                for item in active_runs
            )
            if busy:
                if run.delivery_status != "waiting":
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        delivery_status="waiting",
                    )
                    await event_repository.append(
                        session,
                        run_id,
                        "run.delivery_waiting",
                        {
                            "event_key": f"{run_id}:delivery-waiting",
                            "status": "waiting",
                            "run_id": run_id,
                        },
                        event_key=f"{run_id}:delivery-waiting",
                        status="waiting",
                    )
                return False
        delivered = await self.mark_delivered(run_id)
        if not delivered:
            return False
        await self._emit_run_event(
            run_id,
            "run.delivered",
            {
                "event_key": f"{run_id}:delivered",
                "status": "delivered",
                "run_id": run_id,
            },
        )
        return True

    async def _emit_run_event(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        sink = DatabaseEventSink(run_id)
        await sink.emit(event_type, payload)

    @staticmethod
    def _run_dict(run: Any) -> dict[str, Any]:
        return {
            "id": run.id,
            "thread_id": run.thread_id,
            "user_id": run.user_id,
            "status": run.status,
            "mode": run.mode,
            "kind": run.kind,
            "delivery_status": run.delivery_status,
            "artifact_id": run.artifact_id,
            "parent_run_id": run.parent_run_id,
            "done": run.done_at is not None,
            "delivered": run.delivered_at is not None,
            "input": run.input_json,
            "output": run.output_json,
            "state": run.state_json,
            "error": run.error,
            "created_at": run.created_at,
            "updated_at": run.updated_at,
            "done_at": run.done_at,
            "delivered_at": run.delivered_at,
        }

    @staticmethod
    def _interrupt_payload(result: dict[str, Any]) -> dict[str, Any] | None:
        interrupts = result.get("__interrupt__")
        if not interrupts:
            return None
        first = interrupts[0]
        value = getattr(first, "value", first)
        return value if isinstance(value, dict) else {"value": value}

    @staticmethod
    def _interrupt_status(payload: dict[str, Any]) -> str:
        return (
            "waiting_for_input"
            if payload.get("type") == "information_request"
            else "waiting_for_approval"
        )

