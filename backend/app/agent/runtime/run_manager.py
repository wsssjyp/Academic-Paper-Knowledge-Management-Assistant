"""Thin lifecycle facade over the compiled LangGraph runtime."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from sqlalchemy import text, select
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from app.config import settings
from app.agent.state.definitions import GRAPH_VERSION, RunEvent, RunTransitionConflict, interruption_event, interruption_status, resumption_event, run_execution_branch
from app.agent.state.lifecycle import CheckpointObservation
from app.agent.events import EventSink
from app.agent.runtime.core import AgentRuntime
from app.models.orm import Artifact, Run, Thread
from app.db import session_scope, lease_engine
from app.repositories.artifacts import artifact_repository
from app.repositories.conversation import conversation_repository
from app.repositories.events import event_repository
from app.services.task_dispatch import InvalidRoute, consume_intent, run_route, schedule, schedule_diagnostic
from app.models.orm import utcnow
from app.services.run_event_wakeups import wake_run_after_commit
from app.reliability.errors import classify
from app.repositories.tool_operations import has_uncertain_writes
from app.agent.state.definitions import require_safe_retry

logger = logging.getLogger(__name__)


def _is_workspace_run(run) -> bool:
    return bool(run_execution_branch(run) == "workspace_compile" or run.input_json.get("task_type") or (run.state_json or {}).get("workspace_task_scope"))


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
            if event_type.startswith(("answer.", "tool.", "intent.")):
                raise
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
                middleware=self.runtime.middleware, allowed_tools=self.runtime.allowed_tools,
                graph_kind=self.runtime.graph_kind, specialist_policy=getattr(self.runtime, "specialist_policy", False))
            self._runtimes[run_id].intent_model = getattr(self.runtime, "intent_model", None)
            self._runtimes[run_id].subtask_scheduler = getattr(self.runtime, "subtask_scheduler", None)
        return self._runtimes[run_id]

    async def _observe_checkpoint(self, run: Run) -> CheckpointObservation:
        if run_execution_branch(run) == "workspace_compile":
            statuses = []
            namespace = ("sandbox", "operations", run.user_id, run.id)
            offset = 0
            while True:
                items = await self.runtime.store.asearch(namespace, limit=100, offset=offset)
                statuses.extend(item.value.get("status", "unknown") for item in items)
                if len(items) < 100:
                    break
                offset += len(items)
            return CheckpointObservation(None, None, (), tuple(statuses))
        runtime = self._runtime_for(run.id)
        config = runtime._config(run.thread_id)
        await runtime._check_checkpoint_version(config)
        snapshot = await runtime.graph.aget_state(config)
        statuses = []
        if _is_workspace_run(run) or snapshot.values.get("control", {}).get("task_type"):
            namespaces = (("sandbox", "operations", run.user_id, run.id),
                          (run.user_id, "tool-execution", run.id))
            for namespace in namespaces:
                offset = 0
                while True:
                    items = await runtime.store.asearch(namespace, limit=100, offset=offset)
                    for item in items:
                        if not isinstance(item.value, dict) or not isinstance(item.value.get("status"), str):
                            raise RunTransitionConflict("Workspace operation journal is malformed")
                        statuses.append(item.value["status"])
                    if len(items) < 100:
                        break
                    offset += len(items)
        return CheckpointObservation(snapshot.values.get("control", {}).get("run_id"),
            snapshot.config.get("configurable", {}).get("checkpoint_id"),
            tuple(str(item.id) for item in snapshot.interrupts), tuple(statuses))

    @asynccontextmanager
    async def _execution_lock(self, run_id: str):
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
        if run is None:
            yield False
            return
        async with lease_engine.connect() as connection:
            key = (f"agent:user-execution:{run.user_id}" if getattr(settings, "sandbox_user_enabled", False)
                   else f"conversation:execution:{run.thread_id}")
            locked = bool((await connection.execute(text(
                "SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": key})).scalar())
            try:
                yield locked
            finally:
                if locked:
                    await connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), {"key": key})

    async def execute(self, run_id: str) -> dict[str, Any]:
        async with self._execution_lock(run_id) as locked:
            if not locked:
                return {"control": {"status": "queued"}}
            return await self._execute_locked(run_id)

    async def execute_dispatch(self, dispatch_id, acknowledge=None, *, expected_route=None):
        async with session_scope() as session:
            intent = await consume_intent(session, "run", dispatch_id, lock=False)
            if not intent or intent.routing_blocked:
                return
            run_id = intent.target_id
            if not await conversation_repository.get_run(session, run_id):
                intent = await consume_intent(session, "run", dispatch_id)
                if intent:
                    intent.consumed_at = utcnow()
                return
        async with self._execution_lock(run_id) as locked:
            if locked:
                await self._execute_locked(run_id, dispatch_id=dispatch_id, acknowledge=acknowledge,
                                           expected_route=expected_route)
            else:
                await self._defer_dispatch(dispatch_id)

    @staticmethod
    async def _defer_dispatch(dispatch_id):
        from datetime import timedelta
        async with session_scope() as session:
            intent = await consume_intent(session, "run", dispatch_id)
            if intent:
                intent.next_at = utcnow() + timedelta(seconds=5)

    async def _execute_locked(self, run_id: str, *, dispatch_id=None, acknowledge=None,
                              expected_route=None) -> dict[str, Any]:
        claimed = False
        try:
            async with session_scope() as session:
                run = await conversation_repository.get_run_for_update(session, run_id)
                intent = await consume_intent(session, "run", dispatch_id) if dispatch_id else None
                if dispatch_id and (not intent or intent.routing_blocked):
                    return {}
                if run is None:
                    if intent:
                        intent.consumed_at = utcnow()
                        return {}
                    raise ValueError(f"run not found: {run_id}")
                if intent:
                    if expected_route and run_route(run).key != expected_route:
                        raise InvalidRoute("Run does not belong to this queue")
                    expected_status = "running" if intent.checkpoint_id else "queued"
                    if run.status != expected_status or (run.state_json or {}).get("mcp_cutover_requires_restart"):
                        intent.consumed_at = utcnow()
                        return {}
                    if intent.checkpoint_id:
                        runtime = self._runtime_for(run_id)
                        snapshot = await runtime.graph.aget_state(runtime._config(run.thread_id))
                        if (snapshot.config.get("configurable", {}).get("checkpoint_id") != intent.checkpoint_id
                                or snapshot.values.get("control", {}).get("run_id") != run_id or snapshot.interrupts):
                            intent.consumed_at = utcnow()
                            return {}
                if run.status not in {"queued", "running"} or (run.state_json or {}).get("mcp_cutover_requires_restart"):
                    return {"control": {"status": run.status}, "final_answer": run.output_json}
                thread = await conversation_repository.get_thread(
                    session,
                    run.thread_id,
                )
                if thread is None:
                    raise ValueError(f"thread not found: {run.thread_id}")
                if thread.graph_version != GRAPH_VERSION:
                    if intent:
                        intent.consumed_at = utcnow()
                    return {"control": {"status": "legacy"}}
                if run_execution_branch(run) == "workspace_compile" and run.status == "running":
                    if intent:
                        intent.consumed_at = utcnow()
                    await conversation_repository.transition_run(session, run_id, RunEvent.INTERRUPT)
                    await conversation_repository.update_run(session, run_id,
                        error="Compilation execution was interrupted; reconcile before a new explicit attempt")
                    await conversation_repository.release_run(session, run_id)
                    await schedule_diagnostic(session, run_route(run), run_id,
                                              stage="recovery", error_code="compile_outcome_unknown")
                    return {"control": {"status": "interrupted"}}
                if not await conversation_repository.claim_run(session, run_id, observer=self._observe_checkpoint):
                    if intent:
                        from datetime import timedelta
                        intent.next_at = utcnow() + timedelta(seconds=5)
                    return {"control": {"status": "queued"}}
                if intent:
                    intent.consumed_at = utcnow()
                goal = str(run.input_json.get("goal", ""))
                await conversation_repository.update_run(
                    session,
                    run_id,
                    state={**run.state_json, "checkpoint_thread_id": run.thread_id},
                )

            claimed = True
            if acknowledge is not None:
                try:
                    await acknowledge()
                except Exception:
                    logger.warning("Run was claimed but broker acknowledgement failed: %s", run_id)
            sink = DatabaseEventSink(run_id)
            if run_execution_branch(run) == "workspace_compile":
                return await self._execute_compilation(run, sink)
            runtime = self._runtime_for(run_id)
            result = await self._invoke_task(run_id, runtime.invoke(
                run_id=run_id,
                thread_id=run.thread_id,
                user_id=run.user_id,
                goal=goal,
                mode=run.mode,
                message_id=run.user_message_id,
                context_manual=run.kind == "context",
                research_options=run.input_json.get("research_options"),
                crosspaper_strategy=run.input_json.get("crosspaper_strategy"),
                intent_router=run.input_json.get("intent_router"),
                execution_policy=run.input_json.get("execution_policy"),
                **({key: run.input_json.get(key) for key in ("project_id", "task_type", "target_path", "target_range", "attachment_ids")} if run.input_json.get("project_id") else {}),
            ))
            if result.get("_workspace_cancelled"):
                await runtime.request_cancel(run_id, thread_id=run.thread_id)
                async with session_scope() as session:
                    await conversation_repository.release_run(session, run_id)
                return result
            snapshot = await runtime.graph.aget_state(runtime._config(run.thread_id))
            checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
            interrupt_payload = self._interrupt_payload(result)
            if interrupt_payload is not None:
                interrupt_status = self._interrupt_status(interrupt_payload)
                async with session_scope() as session:
                    current = await conversation_repository.get_run_for_update(session, run_id)
                    if current is None or current.status == "cancelled":
                        return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                    await conversation_repository.transition_run(session, run_id,
                        interruption_event(interrupt_payload),
                        observer=self._observe_checkpoint)
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        checkpoint_id=checkpoint_id,
                        state={
                            **dict(current.state_json or {}),
                            "interrupt": interrupt_payload,
                            "interrupt_type": interrupt_payload.get("type"),
                        },
                    )
                await sink.emit("run.interrupted", interrupt_payload)
                return result

            await self._complete(run_id, run.thread_id, result)
            return result
        except RunTransitionConflict:
            raise
        except Exception as exc:
            if dispatch_id and not claimed:
                raise
            logger.exception("run execution failed run_id=%s", run_id)
            detail = classify(exc)
            async with session_scope() as session:
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status in {"queued", "running", "waiting_for_approval", "waiting_for_input"}:
                    await conversation_repository.transition_run(session, run_id, RunEvent.FAIL)
                    if not detail.budget:
                        await schedule_diagnostic(session, run_route(current), run_id,
                                                  stage="execute", error_code="run_execution_failed")
                    await conversation_repository.update_run(session, run_id,
                        output=getattr(exc, "compilation_result", None),
                        state={**(current.state_json or {}), "error_detail": detail.model_dump(mode="json"),
                            **({"budget_state": exc.budget_state} if hasattr(exc, "budget_state") else {}),
                            **({"context_state": exc.context_state} if hasattr(exc, "context_state") else {}),
                            **({"context_usage": exc.context_usage} if hasattr(exc, "context_usage") else {})},
                        error=detail.message)
            if current is not None and current.status == "failed":
                await DatabaseEventSink(run_id).emit("run.failed", {
                    "event_key": f"{run_id}:execution-failed", "run_id": run_id, "status": "failed",
                    "error": detail.message, "error_detail": detail.model_dump(mode="json")})
                try:
                    if run_execution_branch(current) != "workspace_compile" and not (detail.budget and current.input_json.get("execution_policy")):
                        await self._runtime_for(run_id).request_cancel(run_id, thread_id=current.thread_id, status="failed")
                    async with session_scope() as session:
                        await conversation_repository.release_run(session, run_id)
                except Exception:
                    logger.exception("Failed checkpoint termination for %s", run_id)
            raise

        finally:
            self._runtimes.pop(run_id, None)
            self._active_tasks.pop(run_id, None)

    async def _execute_compilation(self, run, sink):
        from app.workspaces.compilation import compilation_service
        result = await self._invoke_task(run.id, compilation_service.execute(run, sink))
        if result.get("_workspace_cancelled"):
            async with session_scope() as session:
                await conversation_repository.release_run(session, run.id)
            return result
        successful = result["compile"]["exit_code"] == 0
        async with session_scope() as session:
            current = await conversation_repository.get_run_for_update(session, run.id)
            if current is None or current.status == "cancelled":
                await conversation_repository.release_run(session, run.id)
                return {"control": {"status": "cancelled"}}
            await conversation_repository.transition_run(session, run.id,
                RunEvent.COMPLETE if successful else RunEvent.FAIL, observer=self._observe_checkpoint)
            now = datetime.now(timezone.utc)
            await conversation_repository.update_run(session, run.id, output=result,
                done_at=now, delivered_at=now, delivery_status="delivered",
                state={**dict(current.state_json or {}), "done": True, "delivered": True},
                error=None if successful else "LaTeX compilation failed; see compilation diagnostics")
            await conversation_repository.release_run(session, run.id)
        await sink.emit("run.completed" if successful else "run.failed", {
            "run_id": run.id, "status": "completed" if successful else "failed",
            "event_key": f"{run.id}:compile-result", "artifacts": result["artifacts"]})
        await self.dispatch_queued()
        return result

    async def _invoke_task(self, run_id: str, coroutine) -> dict[str, Any]:
        # Cancel the individual Run, never the Redis consumer or API server task.
        task = asyncio.create_task(coroutine, name=f"agent-run-{run_id}")
        self._active_tasks[run_id] = task
        async def watch_cancel():
            while not task.done():
                await asyncio.sleep(0.5)
                async with session_scope() as session:
                    current = await conversation_repository.get_run(session, run_id)
                    if current is not None and current.status == "cancelled":
                        task.cancel()
                        return
        watcher = asyncio.create_task(watch_cancel(), name=f"cancel-watch-{run_id}")
        try:
            result = await task
            if result.get("intent_state") and result.get("control", {}).get("intent_router_mode") == "on":
                # The graph has committed first. SQL is a convenient mirror;
                # Checkpoint remains the authority for resume and recovery.
                async with session_scope() as session:
                    current = await conversation_repository.get_run_for_update(session, run_id)
                    if current is not None:
                        await conversation_repository.update_run(session, run_id,
                            state={**(current.state_json or {}), "intent_state": result["intent_state"]})
            return result
        except asyncio.CancelledError:
            async with session_scope() as session:
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status == "cancelled":
                    return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                if current is not None and current.status in {"queued", "running", "waiting_for_approval", "waiting_for_input"}:
                    await conversation_repository.transition_run(session, run_id, RunEvent.INTERRUPT)
                    await conversation_repository.update_run(session, run_id, error="Execution stopped; workspace commands will not be replayed")
                if current is not None and current.input_json.get("project_id") and not asyncio.current_task().cancelling():
                    return {"_workspace_cancelled": True, "control": {"status": "interrupted"}}
            raise
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
            self._active_tasks.pop(run_id, None)

    async def retry(self, run_id: str, *, budget_update: dict | None = None) -> dict[str, Any]:
        """A terminated checkpoint is never reused as the input to a new turn."""
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None or run.status not in {"failed", "interrupted", "cancelled"}:
                raise ValueError("Run is not retryable")
            require_safe_retry(await has_uncertain_writes(session, run_id) or
                (run.state_json or {}).get("error_detail", {}).get("next_action") == "reconcile")
            policy = run.input_json.get("execution_policy")
            stopped = (run.state_json or {}).get("error_detail", {}).get("budget")
            if policy and stopped:
                update = (budget_update or {}).get("budget") or {}
                expected = (budget_update or {}).get("checkpoint_id")
                snapshot = await self._runtime_for(run_id).graph.aget_state(self._runtime_for(run_id)._config(run.thread_id))
                actual = snapshot.config.get("configurable", {}).get("checkpoint_id")
                if not expected or expected != actual or not snapshot.next:
                    raise ValueError("Budget continuation requires the current pending checkpoint")
                dimension = "max_" + stopped["dimension"]
                old = policy["limits"].get(dimension)
                value = update.get(dimension)
                if not isinstance(value, (int, float)) or isinstance(value, bool) or old is None or value <= max(old, stopped["used"]):
                    raise ValueError("Explicitly increase the exhausted allowance above its used amount")
                limits = dict(policy["limits"])
                for name, limit in update.items():
                    if limit is None or limit <= 0:
                        raise ValueError("Continuation limits must be positive and priced")
                    if limits.get(name) is not None and limit < limits[name]:
                        raise ValueError("Continuation cannot lower an existing limit")
                    limits[name] = limit
                if limits.get("max_cost") is not None and not all((cap.get("pricing") or {}).get("source") for cap in policy.get("models", {}).values()):
                    raise ValueError("Verified model pricing is required for monetary continuation")
                policy = {**policy, "limits": limits}
                run.input_json = {**run.input_json, "execution_policy": policy}
                run.state_json = {**run.state_json, "budget_adjustment": {"checkpoint_id": expected, "limits": limits}}
                await conversation_repository.transition_run(session, run_id, RunEvent.BUDGET_CONTINUE,
                    observer=self._observe_checkpoint, expected_checkpoint_id=expected)
                run.done_at = None
                run.error = None
                result = self._run_dict(run)
                # Publication is performed after commit by the common retry caller.
                await session.flush()
                continuation_id = run.id
                await schedule(session, "run", run.id)
            else:
                continuation_id = None
            if continuation_id:
                pass
            elif _is_workspace_run(run):
                raise ValueError("Resolve unknown operations and start an explicitly authorized new task")
            if (run.state_json or {}).get("mcp_cutover_requires_restart"):
                raise ValueError("Start a new run after MCP migration")
            if not continuation_id:
                scope = {key: value for key, value in run.input_json.items() if key != "goal"}
                retry = await conversation_repository.create_run(session, thread_id=run.thread_id,
                    user_id=run.user_id, goal=run.input_json["goal"], mode=run.mode, kind=run.kind,
                    input_scope=scope, idempotency_key=f"retry:{run_id}")
                result = self._run_dict(retry)
        return result

    async def reconcile_stale_runs(self, *, older_than_seconds: int = 0) -> dict[str, int]:
        """Reconcile under the same process-shared lease used by execution."""
        reconciled = requeued = 0
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max(0, older_than_seconds))
        stale, last_id = [], ""
        while True:
            async with session_scope() as session:
                page = list((await session.execute(select(Run).join(Thread, Thread.id == Run.thread_id)
                    .where(Run.status == "running", Run.updated_at <= cutoff, Run.id > last_id,
                           Thread.graph_version == GRAPH_VERSION)
                    .order_by(Run.id).limit(100))).scalars().all())
            stale.extend(page)
            if len(page) < 100:
                break
            last_id = page[-1].id
        for run in stale:
            async with self._execution_lock(run.id) as locked:
                if not locked:
                    continue
                async with session_scope() as session:
                    run = await conversation_repository.get_run(session, run.id)
                    if run is None or run.status != "running" or run.updated_at > cutoff:
                        continue
                    thread = await conversation_repository.get_thread(session, run.thread_id)
                    if (thread is None or thread.graph_version != GRAPH_VERSION
                            or thread.active_run_id != run.id):
                        continue
                if run_execution_branch(run) == "workspace_compile":
                    async with session_scope() as session:
                        await conversation_repository.transition_run(session, run.id, RunEvent.INTERRUPT)
                        await conversation_repository.update_run(session, run.id,
                            error="Compilation process stopped; no command was replayed; reconcile before retry")
                        await conversation_repository.release_run(session, run.id)
                        await schedule_diagnostic(session, run_route(run), run.id,
                                                  stage="recovery", error_code="compile_outcome_unknown")
                    reconciled += 1
                    continue
                runtime = self._runtime_for(run.id)
                config = runtime._config(run.thread_id)
                await runtime._check_checkpoint_version(config)
                snapshot = await runtime.graph.aget_state(config)
                if snapshot.values.get("control", {}).get("run_id") != run.id:
                    # Admission committed before the first graph input was checkpointed.
                    async with session_scope() as session:
                        await conversation_repository.transition_run(session, run.id, RunEvent.REQUEUE,
                            observer=self._observe_checkpoint)
                        await schedule(session, "run", run.id)
                    requeued += 1
                    continue
                if snapshot.interrupts:
                    payload = getattr(snapshot.interrupts[0], "value", {})
                    async with session_scope() as session:
                        interrupt_payload = self._interrupt_payload({"__interrupt__": snapshot.interrupts})
                        await conversation_repository.transition_run(session, run.id,
                            interruption_event(payload),
                            observer=self._observe_checkpoint)
                        await conversation_repository.update_run(session, run.id,
                            checkpoint_id=snapshot.config.get("configurable", {}).get("checkpoint_id"),
                            state={**dict(run.state_json or {}), "interrupt": interrupt_payload})
                    reconciled += 1
                    continue
                ambiguous = False
                if _is_workspace_run(run):
                    namespace = ("sandbox", "operations", run.user_id, run.id)
                    offset = 0
                    while True:
                        items = await self.runtime.store.asearch(namespace, limit=100, offset=offset)
                        ambiguous |= any(item.value.get("status") in {"started", "unknown"} for item in items)
                        if len(items) < 100:
                            break
                        offset += len(items)
                if ambiguous:
                    async with session_scope() as session:
                        await conversation_repository.transition_run(session, run.id, RunEvent.INTERRUPT)
                        await conversation_repository.update_run(session, run.id,
                            error="Unknown sandbox operation requires reconciliation; no command was replayed")
                        await conversation_repository.release_run(session, run.id)
                        await schedule_diagnostic(session, run_route(run), run.id,
                                                  stage="recovery", error_code="sandbox_outcome_unknown")
                    continue
                if snapshot.values.get("final_answer") is not None and not snapshot.next:
                    await self._complete(run.id, run.thread_id, dict(snapshot.values))
                    reconciled += 1
                    continue
                async with session_scope() as session:
                    await conversation_repository.transition_run(session, run.id, RunEvent.CONTINUE,
                        observer=self._observe_checkpoint)
                    checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
                    if checkpoint_id:
                        await schedule(session, "run", run.id, checkpoint_id=checkpoint_id)
                requeued += 1
        return {"reconciled": reconciled, "requeued": requeued}

    async def resume(self, run_id: str, resume: Any, *, user_id: str | None = None) -> dict[str, Any]:
        async with self._execution_lock(run_id) as locked:
            if not locked:
                raise ValueError("Conversation is executing another request")
            return await self._resume_locked(run_id, resume, user_id=user_id)

    async def _resume_locked(self, run_id: str, resume: Any, *, user_id: str | None = None) -> dict[str, Any]:
        async with session_scope() as session:
            run = await conversation_repository.get_run(session, run_id)
            if run is None or (run.state_json or {}).get("mcp_cutover_requires_restart"):
                raise ValueError("Start a new run after MCP migration")
            if user_id is None or run.user_id != user_id:
                raise ValueError("Run ownership is invalid")
            if run.status not in {"waiting_for_approval", "waiting_for_input"}:
                raise ValueError("Run is not waiting for input")
            interrupt_value = (run.state_json or {}).get("interrupt", {})
            thread = await conversation_repository.get_thread(session, run.thread_id)
            if thread is None or thread.active_run_id != run.id or thread.graph_version != GRAPH_VERSION:
                raise ValueError("Conversation active run does not match")
            expected_interrupt = interrupt_value.get("interrupt_id")
            if expected_interrupt and resume.get("interrupt_id") != expected_interrupt:
                raise ValueError("Interruption identity does not match")
        runtime = self._runtime_for(run_id)
        snapshot = await runtime.graph.aget_state(runtime._config(run.thread_id))
        if snapshot.values.get("control", {}).get("run_id") != run_id or not snapshot.interrupts:
            raise ValueError("Checkpoint interruption does not match the active run")
        actual_checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
        if resume.get("checkpoint_id") and resume["checkpoint_id"] != actual_checkpoint_id:
            raise ValueError("Checkpoint identity is stale")
        if interrupt_value.get("type") == "workspace_authorization":
            if resume.get("type") != "workspace_authorization" or not isinstance(resume.get("approved"), bool):
                raise ValueError("A workspace task authorization decision is required")
            from app.workspaces.service import workspace_service
            async with session_scope() as session:
                locked = await conversation_repository.get_run_for_update(session, run_id)
                if locked is None or locked.user_id != user_id or locked.status != "waiting_for_approval":
                    raise ValueError("Run is no longer waiting for workspace authorization")
                await workspace_service.approve_task(user_id, run_id, resume["approved"], session=session)
                await conversation_repository.transition_run(session, run_id,
                    resumption_event(locked.status),
                    user_id=user_id, observer=self._observe_checkpoint,
                    expected_checkpoint_id=resume.get("checkpoint_id"), expected_interrupt_id=resume.get("interrupt_id"))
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
            await decide_approvals(run_id, decisions, user_id, observer=self._observe_checkpoint,
                expected_checkpoint_id=resume.get("checkpoint_id"), expected_interrupt_id=resume.get("interrupt_id"))
        elif interrupt_value.get("type") in {"context_recovery", "intent_recovery"}:
            from app.agent.state.definitions import require_context_recovery, require_intent_recovery
            if interrupt_value["type"] == "intent_recovery":
                require_intent_recovery(resume)
            else:
                require_context_recovery(resume)
            async with session_scope() as session:
                locked = await conversation_repository.get_run_for_update(session, run_id)
                if locked is None or locked.status != "waiting_for_input":
                    raise ValueError("Run is no longer waiting for recognition/context recovery")
                await conversation_repository.transition_run(session, run_id,
                    resumption_event(locked.status), user_id=user_id, observer=self._observe_checkpoint,
                    expected_checkpoint_id=resume.get("checkpoint_id"), expected_interrupt_id=resume.get("interrupt_id"))
        else:
            if resume.get("type") != "information_request" or not resume.get("information"):
                raise ValueError("Information is required for this interruption")
            async with session_scope() as session:
                locked = await conversation_repository.get_run_for_update(session, run_id)
                if locked is None or locked.status != "waiting_for_input":
                    raise ValueError("Run is no longer waiting for input")
                await conversation_repository.transition_run(session, run_id,
                    resumption_event(locked.status),
                    user_id=user_id, observer=self._observe_checkpoint,
                    expected_checkpoint_id=resume.get("checkpoint_id"), expected_interrupt_id=resume.get("interrupt_id"))
        try:
            result = await self._invoke_task(run_id, self._runtime_for(run_id).resume(run_id=run_id, thread_id=run.thread_id, resume=resume))
            if result.get("_workspace_cancelled"):
                await runtime.request_cancel(run_id, thread_id=run.thread_id)
                async with session_scope() as session:
                    await conversation_repository.release_run(session, run_id)
                return result
            snapshot = await runtime.graph.aget_state(runtime._config(run.thread_id))
            checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
            interrupt_payload = self._interrupt_payload(result)
            async with session_scope() as session:
                run = await conversation_repository.get_run_for_update(session, run_id)
                if run is None:
                    raise ValueError(f"run not found: {run_id}")
                if run.status == "cancelled":
                    return {"_workspace_cancelled": True, "control": {"status": "cancelled"}}
                if interrupt_payload is not None:
                    interrupt_status = self._interrupt_status(interrupt_payload)
                    await conversation_repository.transition_run(session, run_id,
                        interruption_event(interrupt_payload),
                        observer=self._observe_checkpoint)
                    await conversation_repository.update_run(
                        session,
                        run_id,
                        checkpoint_id=checkpoint_id,
                        state={
                            **dict(run.state_json or {}),
                            "interrupt": interrupt_payload,
                            "interrupt_type": interrupt_payload.get("type"),
                        },
                    )
                else:
                    await conversation_repository.transition_run(session, run_id, RunEvent.CONTINUE,
                        observer=self._observe_checkpoint)
            if interrupt_payload is None:
                async with session_scope() as session:
                    run = await conversation_repository.get_run(session, run_id)
                if run is not None:
                    await self._complete(run_id, run.thread_id, result)
            return result
        except RunTransitionConflict:
            raise
        except Exception as exc:
            logger.exception("run resume failed run_id=%s", run_id)
            detail = classify(exc)
            async with session_scope() as session:
                current = await conversation_repository.get_run_for_update(session, run_id)
                if current is not None and current.status in {"queued", "running", "waiting_for_approval", "waiting_for_input"}:
                    await conversation_repository.transition_run(session, run_id, RunEvent.FAIL)
                    if not detail.budget:
                        await schedule_diagnostic(session, run_route(current), run_id,
                                                  stage="resume", error_code="run_resume_failed")
                    await conversation_repository.update_run(session, run_id, error=detail.message,
                        state={**(current.state_json or {}), "error_detail": detail.model_dump(mode="json"),
                            **({"budget_state": exc.budget_state} if hasattr(exc, "budget_state") else {}),
                            **({"context_state": exc.context_state} if hasattr(exc, "context_state") else {}),
                            **({"context_usage": exc.context_usage} if hasattr(exc, "context_usage") else {})})
            if current is not None and current.status == "failed":
                await DatabaseEventSink(run_id).emit("run.failed", {
                    "event_key": f"{run_id}:resume-failed", "run_id": run_id, "status": "failed",
                    "error": detail.message, "error_detail": detail.model_dump(mode="json")})
                try:
                    if run_execution_branch(current) != "workspace_compile" and not (detail.budget and current.input_json.get("execution_policy")):
                        await self._runtime_for(run_id).request_cancel(run_id, thread_id=current.thread_id, status="failed")
                    async with session_scope() as session:
                        await conversation_repository.release_run(session, run_id)
                except Exception:
                    logger.exception("Failed checkpoint termination for %s", run_id)
            raise

        finally:
            self._runtimes.pop(run_id, None)
            self._active_tasks.pop(run_id, None)

    async def cancel(self, run_id: str, *, user_id: str | None = None) -> None:
        async with session_scope() as session:
            run = await conversation_repository.get_run_for_update(session, run_id)
            if run is None:
                raise RunTransitionConflict("Run not found")
            await conversation_repository.transition_run(session, run_id, RunEvent.CANCEL, user_id=user_id)
            thread = await conversation_repository.get_thread(session, run.thread_id)
            owns_checkpoint = thread is not None and thread.active_run_id == run.id
        if not owns_checkpoint:
            await self.dispatch_queued()
            return
        task = self._active_tasks.get(run_id)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        async with self._execution_lock(run_id) as locked:
            if not locked:
                return
            if run_execution_branch(run) != "workspace_compile":
                await self._runtime_for(run_id).request_cancel(run_id, thread_id=run.thread_id)
            async with session_scope() as session:
                await conversation_repository.release_run(session, run_id)
        await self.dispatch_queued()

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
            if current.status == "completed":
                return  # Delivery retries own the existing completion ledger.
            if _is_workspace_run(current):
                observation = await self._observe_checkpoint(current)
                if any(status in {"started", "unknown"} for status in observation.sandbox_operation_statuses):
                    await conversation_repository.transition_run(session, run_id, RunEvent.INTERRUPT)
                    await conversation_repository.update_run(session, run_id, output=output,
                        error="Unknown sandbox operation requires reconciliation; no command was replayed")
                    await conversation_repository.release_run(session, run_id)
                    return
            await conversation_repository.transition_run(session, run_id, RunEvent.COMPLETE,
                observer=self._observe_checkpoint)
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
                    "collaboration_outcome": output.get("collaboration_outcome"),
                }
            now = datetime.now(timezone.utc)
            await conversation_repository.update_run(
                session,
                run_id,
                output=output,
                state={
                    **dict(current.state_json if current is not None else {}),
                    "validation": validation,
                    "collaboration_outcome": final_answer.get("collaboration_outcome"),
                    "receipt_count": len(result.get("receipts", [])),
                    "evidence_count": len(result.get("evidence", [])),
                    "checkpoint_thread_id": thread_id,
                    "memory_sync": result.get("memory_sync", {}),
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
        try:
            from app.agent.memory.updates import notes_service
            if current.kind != "context":
                await notes_service.reconcile_run(run_id, current.user_id,
                    result.get("control", {}).get("project_id") or current.input_json.get("project_id"), result)
        except Exception:
            logger.exception("Work note update remains pending for %s", run_id)
        try:
            await self._deliver(run_id)
        except Exception:
            logger.exception("Completed result is retained; delivery remains pending: %s", run_id)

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
            if current is None or current.status == "completed":
                return
            await conversation_repository.transition_run(session, run_id, RunEvent.COMPLETE,
                observer=self._observe_checkpoint)
            await conversation_repository.update_run(
                session,
                run_id,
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
            thread = await conversation_repository.get_thread(session, run.thread_id)
            if thread is None or thread.graph_version != GRAPH_VERSION:
                raise RunTransitionConflict("Delivery conversation graph version is unsupported")
            if run.status != "completed":
                raise RunTransitionConflict("Only a completed Run can be delivered")
            runtime = self._runtime_for(run_id)
            config = runtime._config(run.thread_id)
            await runtime._check_checkpoint_version(config)
            snapshot = await runtime.graph.aget_state(config)
            if snapshot.values.get("control", {}).get("run_id") != run_id:
                raise RuntimeError("Delivery checkpoint does not match the active run")
            answer_id = f"{run_id}:answer"
            updates = {"delivery": {"run_id": run_id, "status": "delivered", "message_id": answer_id}}
            if run.kind != "context" and not any(getattr(message, "id", None) == answer_id for message in snapshot.values.get("messages", [])):
                updates["messages"] = [AIMessage(id=answer_id, content=str((run.output_json or {}).get("summary", "")),
                    additional_kwargs={"run_id": run_id, "artifact_id": run.artifact_id})]
            await runtime.graph.aupdate_state(config, updates, as_node="finalize")
            run.checkpoint_id = (await runtime.graph.aget_state(config)).config["configurable"].get("checkpoint_id")
            await conversation_repository.update_run(
                session,
                run_id,
                delivery_status="delivered",
                delivered_at=datetime.now(timezone.utc),
                state={
                    **dict(run.state_json or {}),
                    "done": True,
                    "delivered": True,
                },
            )
            await conversation_repository.release_run(session, run_id)
            wake_run_after_commit(session, run_id)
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
            try:
                if await self._deliver(run.id):
                    delivered += 1
            except Exception:
                logger.exception("Result delivery remains pending: %s", run.id)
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
            thread = await conversation_repository.get_thread(session, run.thread_id)
            if thread is None or thread.graph_version != GRAPH_VERSION:
                raise RunTransitionConflict("Delivery conversation graph version is unsupported")
            active_runs = await conversation_repository.list_runs(
                session,
                run.thread_id,
            )
            busy = any(
                item.id != run_id
                and item.status
                in {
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
        await self.dispatch_queued()
        self._runtimes.pop(run_id, None)
        return True

    async def dispatch_queued(self, *, limit: int = 100) -> int:
        """The durable SQL queue remains authoritative if Redis publication is lost."""
        async with session_scope() as session:
            candidates = list((await session.execute(select(Run).join(Thread, Thread.id == Run.thread_id)
                .where(Thread.graph_version == GRAPH_VERSION,
                    (Thread.active_run_id.is_(None) | (Thread.active_run_id == Run.id)), Run.status == "queued")
                .distinct(Run.thread_id).order_by(Run.thread_id, Run.queue_sequence).limit(limit))).scalars().all())
        async with session_scope() as session:
            for run in candidates:
                await schedule(session, "run", run.id)
        return len(candidates)

    async def terminate_pending(self, *, limit: int = 100) -> int:
        """A failed checkpoint cleanup keeps its active identity until retried."""
        async with session_scope() as session:
            candidates = list((await session.execute(select(Run).join(Thread, Thread.active_run_id == Run.id)
                .where(Run.status.in_(("failed", "cancelled")), Thread.graph_version == GRAPH_VERSION)
                .limit(limit))).scalars().all())
        terminated = 0
        for run in candidates:
            async with self._execution_lock(run.id) as locked:
                if not locked:
                    continue
                try:
                    if run_execution_branch(run) != "workspace_compile":
                        await self._runtime_for(run.id).request_cancel(run.id, thread_id=run.thread_id, status=run.status)
                    async with session_scope() as session:
                        await conversation_repository.release_run(session, run.id)
                    terminated += 1
                    self._runtimes.pop(run.id, None)
                except Exception:
                    logger.exception("Active identity retained pending checkpoint termination: %s", run.id)
        return terminated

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
            "queue_sequence": run.queue_sequence, "user_message_id": run.user_message_id,
            "checkpoint_id": run.checkpoint_id,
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
        payload = dict(value) if isinstance(value, dict) else {"value": value}
        payload.setdefault("interrupt_id", getattr(first, "id", None))
        return payload

    @staticmethod
    def _interrupt_status(payload: dict[str, Any]) -> str:
        return interruption_status(payload)
