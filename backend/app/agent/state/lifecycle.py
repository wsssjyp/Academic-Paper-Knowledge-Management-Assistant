"""Transactional Run transitions. Callers supply observations, never guard decisions.

The caller owns commit/rollback. Locks are always Thread then Run. The execution
lease additionally serializes Checkpoint/Store observations with graph execution.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.state.definitions import (GRAPH_VERSION, RunEvent, RunTransitionFacts,
                                        RunTransitionConflict, resolve_run_transition,
                                        UNCERTAIN_TOOL_OPERATION_STATUSES)
from app.models.orm import Run, Thread, ToolOperation, ToolApproval, utcnow
from app.models.workspace import WorkspaceTaskAuthorization
from app.repositories.events import event_repository


@dataclass(frozen=True)
class CheckpointObservation:
    run_id: str | None
    checkpoint_id: str | None
    interrupt_ids: tuple[str, ...] = ()
    sandbox_operation_statuses: tuple[str, ...] = ()


Observer = Callable[[Run], Awaitable[CheckpointObservation]]


async def lock_run(session: AsyncSession, run_id: str) -> tuple[Thread, Run]:
    thread_id = await session.scalar(select(Run.thread_id).where(Run.id == run_id))
    if thread_id is None:
        raise RunTransitionConflict("Run not found")
    thread = (await session.execute(select(Thread).where(Thread.id == thread_id)
              .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    run = (await session.execute(select(Run).where(Run.id == run_id)
           .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if thread is None or run is None:
        raise RunTransitionConflict("Run or conversation no longer exists")
    return thread, run


async def _audit(session: AsyncSession, run: Run, source: str | None,
                 event: RunEvent | str, target: str) -> None:
    run.lifecycle_revision = int(run.lifecycle_revision or 0) + 1
    run.updated_at = utcnow()
    await event_repository.append(session, run.id, "run.lifecycle", {
        "old_status": source, "new_status": target,
        "trigger": str(event.value if isinstance(event, RunEvent) else event),
        "revision": run.lifecycle_revision,
    }, event_key=f"{run.id}:lifecycle:{run.lifecycle_revision}", status=target)


async def initialize_run(session: AsyncSession, thread: Thread, run: Run) -> None:
    facts = RunTransitionFacts(owner_matches=thread.user_id == run.user_id,
                               graph_matches=thread.graph_version == GRAPH_VERSION)
    rule = resolve_run_transition(None, RunEvent.CREATE, facts)
    setattr(run, "status", rule.target)
    await session.flush()
    await _audit(session, run, None, RunEvent.CREATE, rule.target)


async def transition_run(session: AsyncSession, run_id: str, event: RunEvent | str, *,
                         user_id: str | None = None, observer: Observer | None = None,
                         expected_checkpoint_id: str | None = None,
                         expected_interrupt_id: str | None = None) -> Run:
    thread, run = await lock_run(session, run_id)
    source = run.status
    observation = await observer(run) if observer else None
    first = await session.scalar(select(Run.id).where(Run.thread_id == thread.id,
        Run.status == "queued").order_by(Run.queue_sequence).limit(1))
    blocker = await session.scalar(select(Run.id).where(Run.thread_id == thread.id,
        Run.id != run.id,
        ((Run.status.in_(("running", "waiting_for_approval", "waiting_for_input"))) |
         ((Run.status == "completed") & (Run.delivery_status != "delivered")))).limit(1))
    operations = list((await session.execute(select(ToolOperation).where(
        ToolOperation.run_id == run.id).with_for_update())).scalars().all())
    approvals = list((await session.execute(select(ToolApproval).join(ToolOperation,
        ToolOperation.id == ToolApproval.operation_id).where(ToolOperation.run_id == run.id)
        .with_for_update())).scalars().all())
    interrupt = (run.state_json or {}).get("interrupt", {})
    expected_calls = {str(call["tool_call_id"]) for call in interrupt.get("tool_calls", [])}
    now = utcnow()
    approvals_resolved = bool(expected_calls) and all(any(
        operation.call_id == call and operation.execution_id == run.id
        and any(approval.operation_id == operation.id
                and approval.status in {"approve", "reject"}
                and approval.approver_id == run.user_id
                and approval.arguments_hash == operation.arguments_hash
                and approval.expires_at > now for approval in approvals)
        for operation in operations) for call in expected_calls)
    if interrupt.get("type") == "workspace_authorization":
        authorization = await session.get(WorkspaceTaskAuthorization, run.id, with_for_update=True)
        approvals_resolved = bool(authorization and authorization.user_id == run.user_id
            and authorization.project_id == (run.input_json or {}).get("project_id")
            and authorization.status in {"approved", "rejected"} and authorization.expires_at > now)
    actual_interrupts = observation.interrupt_ids if observation else ()
    recorded_interrupt = interrupt.get("interrupt_id")
    resume_event = event in {RunEvent.RESUME_APPROVAL, RunEvent.RESUME_INPUT}
    checkpoint_matches = bool(observation and observation.run_id == run.id
        and observation.checkpoint_id
        and (not resume_event or run.checkpoint_id == observation.checkpoint_id)
        and (not expected_checkpoint_id or expected_checkpoint_id == observation.checkpoint_id))
    interrupt_matches = bool(actual_interrupts)
    if resume_event:
        interrupt_matches = bool(recorded_interrupt and recorded_interrupt in actual_interrupts
            and expected_interrupt_id == recorded_interrupt)
    stopped_budget = (run.state_json or {}).get("error_detail", {}).get("budget") or {}
    adjusted_limit = (run.input_json or {}).get("execution_policy", {}).get("limits", {}).get("max_" + str(stopped_budget.get("dimension", "")))
    raised_budget = bool(stopped_budget and adjusted_limit is not None
        and adjusted_limit > max(stopped_budget.get("limit", 0), stopped_budget.get("used", 0)))
    facts = RunTransitionFacts(
        owner_matches=thread.user_id == run.user_id and (user_id is None or user_id == run.user_id),
        graph_matches=thread.graph_version == GRAPH_VERSION,
        active_matches=thread.active_run_id == run.id,
        active_available=thread.active_run_id in {None, run.id},
        queue_first=first == run.id, queue_unblocked=blocker is None,
        checkpoint_matches=checkpoint_matches, interrupt_matches=interrupt_matches,
        approvals_resolved=approvals_resolved,
        unknown_operations=(bool((run.input_json or {}).get("task_type") or (run.state_json or {}).get("workspace_task_scope")) and observation is None) or any(op.status in UNCERTAIN_TOOL_OPERATION_STATUSES for op in operations)
            or bool(observation and any(status in {"started", "unknown"}
                                       for status in observation.sandbox_operation_statuses)),
        initial_input_committed=observation is None or bool(run.checkpoint_id or observation.run_id == run.id),
        maintenance_graph_matches=thread.graph_version in {"legacy", "phase20-v1"},
        budget_adjustment_valid=bool(expected_checkpoint_id and raised_budget
            and (run.state_json or {}).get("budget_adjustment", {}).get("checkpoint_id") == expected_checkpoint_id),
    )
    rule = resolve_run_transition(source, event, facts)
    if rule.idempotent:
        return run
    if event == RunEvent.CLAIM:
        thread.active_run_id = run.id
    setattr(run, "status", rule.target)
    await _audit(session, run, source, event, rule.target)
    await session.flush()
    return run
