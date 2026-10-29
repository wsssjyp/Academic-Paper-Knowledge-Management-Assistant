"""Transactional operation and approval records for the internal MCP service."""
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.orm import ToolOperation, ToolApproval, Run, Thread
from app.agent.state.lifecycle import lock_run, transition_run
from app.agent.state.definitions import RunEvent, RunTransitionConflict, UNCERTAIN_TOOL_OPERATION_STATUSES
from app.mcp_tools.contracts import CONTRACTS, CONTRACT_VERSION, ToolFailure
from app.mcp_tools.security import argument_hash, operation_id

async def has_uncertain_writes(session: AsyncSession, run_id: str) -> bool:
    names = [name for name, contract in CONTRACTS.items() if not contract.read_only]
    return await session.scalar(select(ToolOperation.id).where(ToolOperation.run_id == run_id,
        ToolOperation.tool_name.in_(names),
        ToolOperation.status.in_(UNCERTAIN_TOOL_OPERATION_STATUSES)).limit(1)) is not None

async def require_run(session: AsyncSession, root_id: str, *, lock: bool = False, active: bool = True) -> Run:
    if lock:
        try:
            _, run = await lock_run(session, root_id)
        except RunTransitionConflict as exc:
            raise ToolFailure("forbidden", "Execution is unavailable") from exc
    else:
        run = await session.get(Run, root_id)
    if run is None:
        raise ToolFailure("forbidden", "Execution is unavailable")
    thread = await session.get(Thread, run.thread_id)
    if thread is None or thread.user_id != run.user_id:
        raise ToolFailure("forbidden", "Execution is unavailable")
    if (run.state_json or {}).get("mcp_cutover_requires_restart"):
        raise ToolFailure("cutover", "Start a new run after MCP migration")
    if active and run.status not in {"running", "waiting_for_approval", "waiting_for_input"}:
        raise ToolFailure("inactive_run", "Execution is no longer active")
    return run

async def ensure_operation(session: AsyncSession, run: Run, execution_id: str,
                           call_id: str, tool_name: str, arguments: dict[str, Any]) -> ToolOperation:
    identifier = operation_id(run.id, execution_id, call_id)
    digest = argument_hash(arguments)
    if not CONTRACTS[tool_name].read_only:
        business_arguments = {k: v for k, v in arguments.items() if k != "reason"}
        business_digest = argument_hash(business_arguments)
        await session.execute(text(
            "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"tool-write:{run.user_id}:{tool_name}:{business_digest}"})
        blocker = await session.scalar(select(ToolOperation.id).where(
            ToolOperation.user_id == run.user_id, ToolOperation.tool_name == tool_name,
            ToolOperation.arguments.contains(business_arguments), ToolOperation.id != identifier,
            ToolOperation.status.in_(UNCERTAIN_TOOL_OPERATION_STATUSES)).limit(1))
        if blocker is not None:
            from app.reliability.errors import detail_for
            raise ToolFailure("unknown_result", "A matching write needs reconciliation",
                detail=detail_for("unknown_result", operation_id=blocker))
    await session.execute(insert(ToolOperation).values(
        id=identifier, run_id=run.id, execution_id=execution_id, call_id=call_id,
        user_id=run.user_id, tool_name=tool_name, contract_version=CONTRACT_VERSION,
        arguments=arguments, arguments_hash=digest, status="pending",
        created_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=[ToolOperation.id]))
    operation = await session.get(ToolOperation, identifier, with_for_update=True)
    if operation is None or operation.arguments_hash != digest or operation.tool_name != tool_name:
        raise ToolFailure("operation_conflict", "Operation parameters changed")
    return operation

async def prepare_approval(root_id: str, execution_id: str, call_id: str,
                           tool_name: str, arguments: dict[str, Any]) -> None:
    from app.db import session_scope
    arguments = CONTRACTS[tool_name].args.model_validate(arguments).model_dump()
    async with session_scope() as session:
        run = await require_run(session, root_id, lock=True)
        operation = await ensure_operation(session, run, execution_id, call_id, tool_name, arguments)
        approval = await session.scalar(select(ToolApproval).where(ToolApproval.operation_id == operation.id))
        if approval is None:
            session.add(ToolApproval(operation_id=operation.id, arguments_hash=operation.arguments_hash,
                                     expires_at=datetime.now(timezone.utc) + timedelta(hours=24)))

async def decide_approvals(root_id: str, decisions: dict[str, str], user_id: str, *,
                           observer=None, expected_checkpoint_id=None, expected_interrupt_id=None) -> None:
    from app.db import session_scope
    async with session_scope() as session:
        run = await require_run(session, root_id, lock=True)
        if run.user_id != user_id or run.status != "waiting_for_approval":
            raise RunTransitionConflict("Run is not waiting for your approval")
        now = datetime.now(timezone.utc)
        for call_id, action in decisions.items():
            if action not in {"approve", "reject"}:
                raise RunTransitionConflict("Unknown approval decision")
            identifier = operation_id(root_id, root_id, call_id)
            operation = await session.get(ToolOperation, identifier, with_for_update=True)
            approval = await session.scalar(select(ToolApproval).where(ToolApproval.operation_id == identifier))
            if operation is None or approval is None or approval.arguments_hash != operation.arguments_hash:
                raise RunTransitionConflict("Approval is not bound to the pending operation")
            if approval.status != "pending":
                raise RunTransitionConflict("Approval was already decided")
            if approval.expires_at <= now:
                # A new explicit decision starts a fresh approval validity window.
                approval.expires_at = now + timedelta(hours=24)
            approval.status = action
            approval.approver_id = user_id
            approval.decided_at = now
            if action == "reject":
                operation.status = "rejected"
        await session.flush()
        await transition_run(session, root_id, RunEvent.RESUME_APPROVAL, user_id=user_id, observer=observer,
            expected_checkpoint_id=expected_checkpoint_id, expected_interrupt_id=expected_interrupt_id)

async def check_approval(session: AsyncSession, operation: ToolOperation) -> None:
    approval = await session.scalar(select(ToolApproval).where(ToolApproval.operation_id == operation.id))
    if (approval is None or approval.status != "approve" or approval.approver_id != operation.user_id
        or approval.arguments_hash != operation.arguments_hash):
        raise ToolFailure("approval_required", "Bound user approval is required")
    if approval.expires_at <= datetime.now(timezone.utc):
        raise ToolFailure("approval_expired", "Approve this operation again")


async def claim_write(session: AsyncSession, operation: ToolOperation) -> str:
    """Caller holds the operation row lock; commit this claim BEFORE any side effect.

    executing/unknown are never reclaimed on a timeout or service restart.
    Approval alone is not an execution lease and does not permit a second attempt.
    """
    if operation.status != "pending":
        raise ToolFailure("unknown_result", "Write is already claimed or needs reconciliation")
    await check_approval(session, operation)
    attempt = str(uuid4())
    operation.status = "executing"
    operation.attempt_id = attempt
    operation.started_at = datetime.now(timezone.utc)
    return attempt


def require_write_owner(operation: ToolOperation | None, attempt: str) -> None:
    if operation is None or operation.status != "executing" or operation.attempt_id != attempt:
        raise ToolFailure("unknown_result", "Write execution ownership changed; reconcile the operation")
