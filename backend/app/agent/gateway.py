"""Policy enforcement and persistence gateway for Agent tools."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from app.agent.tools.base import (
    BaseTool,
    RecoveryStrategy,
    ToolError,
    ToolExecutionError,
    ToolMetadata,
    ToolPermissionError,
    ToolRateLimitError,
    ToolResult,
    ToolRiskLevel,
    ToolTimeoutError,
)
from app.agent.tools.registry import ToolRegistry, tool_registry
from app.models.agent import (
    ApprovalRecord,
    ApprovalStatus,
    FailureCode,
    RunStatus,
    ToolCallRecord,
    ToolCallStatus,
    utc_now,
)
from app.repositories.agent import AgentStore, ToolCallRepository, agent_store


class ToolPolicy:
    """Resolve the effective tool scope and approval requirements."""

    def __init__(
        self,
        *,
        mode_allowed_tools: dict[str, Iterable[str]] | None = None,
        user_permissions: Iterable[str] | None = None,
        policy_allowlist: Iterable[str] | None = None,
    ) -> None:
        self.mode_allowed_tools = {
            mode: set(tools)
            for mode, tools in (mode_allowed_tools or {}).items()
        }
        self.user_permissions = (
            set(user_permissions)
            if user_permissions is not None
            else None
        )
        self.policy_allowlist = (
            set(policy_allowlist)
            if policy_allowlist is not None
            else None
        )

    def resolve_allowed_tools(
        self,
        mode: str,
        router_allowed_tools: Iterable[str] | None = None,
    ) -> set[str] | None:
        scopes: list[set[str]] = []
        if router_allowed_tools is not None:
            scopes.append(set(router_allowed_tools))
        mode_scope = self.mode_allowed_tools.get(mode)
        if mode_scope is not None:
            scopes.append(mode_scope)
        if self.user_permissions is not None:
            scopes.append(self.user_permissions)
        if self.policy_allowlist is not None:
            scopes.append(self.policy_allowlist)
        if not scopes:
            return None
        allowed = set(scopes[0])
        for scope in scopes[1:]:
            allowed.intersection_update(scope)
        return allowed

    def require_allowed(
        self,
        tool_name: str,
        mode: str,
        router_allowed_tools: Iterable[str] | None = None,
    ) -> None:
        allowed = self.resolve_allowed_tools(mode, router_allowed_tools)
        if allowed is not None and tool_name not in allowed:
            raise ToolPermissionError(
                f"tool is not allowed in the current policy scope: {tool_name}",
                details={"tool_name": tool_name, "mode": mode},
            )

    @staticmethod
    def requires_approval(metadata: ToolMetadata) -> bool:
        return (
            metadata.requires_approval
            or metadata.side_effect
            or metadata.risk_level == ToolRiskLevel.HIGH
        )


class ToolGatewayOutcome(BaseModel):
    """Stable result returned by the gateway after persistence."""

    status: ToolCallStatus
    tool_call: ToolCallRecord
    approval: ApprovalRecord | None = None
    data: Any = None


class ToolRateLimiter:
    """In-process sliding-window limiter for tool calls."""

    def __init__(self) -> None:
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(
        self,
        metadata: ToolMetadata,
        *,
        actor_id: str,
    ) -> None:
        limit = metadata.rate_limit
        if limit is None:
            return
        scope_key = (
            actor_id
            if limit.scope == "actor"
            else metadata.name
        )
        now = time.monotonic()
        cutoff = now - limit.window_seconds
        async with self._lock:
            calls = self._calls[scope_key]
            while calls and calls[0] <= cutoff:
                calls.popleft()
            if len(calls) >= limit.max_calls:
                raise ToolRateLimitError(
                    details={
                        "tool_name": metadata.name,
                        "scope": limit.scope,
                        "window_seconds": limit.window_seconds,
                        "max_calls": limit.max_calls,
                    }
                )
            calls.append(now)


class ToolGateway:
    """Validate, authorize, persist, execute, and recover tool calls."""

    def __init__(
        self,
        store: AgentStore | None = None,
        registry: ToolRegistry | None = None,
        policy: ToolPolicy | None = None,
        rate_limiter: ToolRateLimiter | None = None,
    ) -> None:
        self.store = store or agent_store
        self.registry = registry or tool_registry
        self.policy = policy or ToolPolicy()
        self.rate_limiter = rate_limiter or ToolRateLimiter()

    async def execute(
        self,
        run_id: str,
        step_id: str,
        tool_name: str,
        args: dict[str, Any] | BaseModel,
        *,
        actor_id: str = "local",
        mode: str = "fixed",
        router_allowed_tools: Iterable[str] | None = None,
    ) -> ToolGatewayOutcome:
        """Execute one idempotent tool call through the gateway."""
        tool = self.registry.get(tool_name)
        validated = tool.validate_args(args)
        self.policy.require_allowed(tool_name, mode, router_allowed_tools)

        run = self.store.runs.get(run_id)
        if run is None:
            raise ToolExecutionError(f"run not found: {run_id}")
        step = self.store.steps.get(step_id)
        if step is None:
            raise ToolExecutionError(f"step not found: {step_id}")

        canonical_args = validated.model_dump(mode="json")
        idempotency_key = ToolCallRepository.build_idempotency_key(
            tool_name,
            step.action_id,
            canonical_args,
        )
        existing = self.store.tool_calls.find_by_idempotency_key(
            idempotency_key
        )
        if existing is not None:
            return self._outcome_for_call(existing)

        await self.rate_limiter.check(tool.metadata, actor_id=actor_id)

        tool_call = self.store.tool_calls.create(
            run_id,
            step_id,
            step.action_id,
            tool_name,
            args_json=canonical_args,
            arguments_snapshot_json=canonical_args,
            idempotency_key=idempotency_key,
            actor_id=actor_id,
        )
        if self.policy.requires_approval(tool.metadata):
            return self._request_approval(tool_call, tool.metadata)
        return await self._execute_call(tool, tool_call.id)

    async def retry(
        self,
        tool_call_id: str,
        *,
        actor_id: str = "local",
    ) -> ToolGatewayOutcome:
        """Retry a known failed call while preserving action and key identity."""
        tool_call = self.store.tool_calls.get(tool_call_id)
        if tool_call is None:
            raise ToolExecutionError(f"tool call not found: {tool_call_id}")
        if tool_call.status in {
            ToolCallStatus.SUCCEEDED,
            ToolCallStatus.AWAITING_APPROVAL,
            ToolCallStatus.EXECUTING,
            ToolCallStatus.PENDING,
        }:
            return self._outcome_for_call(tool_call)
        if tool_call.status == ToolCallStatus.UNKNOWN:
            raise ToolExecutionError(
                "UNKNOWN tool calls require reconciliation before retry",
            )
        tool = self.registry.get(tool_call.tool_name)
        if tool_call.attempt > tool.metadata.max_retries:
            raise ToolExecutionError("tool call retry budget is exhausted")
        run = self.store.runs.get(tool_call.run_id)
        mode = run.mode if run is not None else "fixed"
        self.policy.require_allowed(tool_call.tool_name, mode)
        await self.rate_limiter.check(tool.metadata, actor_id=actor_id)
        return await self._execute_call(
            tool,
            tool_call.id,
            start_attempt=tool_call.attempt + 1,
        )

    async def decide_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        actor_id: str = "local",
        reason: str | None = None,
    ) -> ToolGatewayOutcome:
        """Persist an approval decision before any approved tool execution."""
        approval = self.store.approvals.get(approval_id)
        if approval is None:
            raise ToolExecutionError(f"approval not found: {approval_id}")
        if approval.status != ApprovalStatus.PENDING:
            tool_call = self.store.tool_calls.get(approval.tool_call_id)
            if tool_call is None:
                raise ToolExecutionError("approval has no tool call")
            return self._outcome_for_call(tool_call, approval)

        status = (
            ApprovalStatus.APPROVED
            if approved
            else ApprovalStatus.REJECTED
        )
        updated = self.store.approvals.decide(
            approval_id,
            status,
            actor_id=actor_id,
            decision_reason=reason,
        )
        if updated is None:
            current = self.store.approvals.get(approval_id)
            tool_call = self.store.tool_calls.get(approval.tool_call_id)
            if current is None or tool_call is None:
                raise ToolExecutionError("approval decision was not persisted")
            return self._outcome_for_call(tool_call, current)
        tool_call = self.store.tool_calls.get(updated.tool_call_id)
        if tool_call is None:
            raise ToolExecutionError("approval has no tool call")
        if approved:
            tool_call = self.store.tool_calls.update(
                tool_call.id,
                status=ToolCallStatus.PENDING,
            )
            self._resume_run(tool_call.run_id)
            self.store.events.append(
                tool_call.run_id,
                "approval_decided",
                {"approval_id": approval_id, "approved": True},
            )
            self._save_checkpoint(tool_call, approval=updated)
            tool = self.registry.get(tool_call.tool_name)
            await self.rate_limiter.check(tool.metadata, actor_id=actor_id)
            return await self._execute_call(tool, tool_call.id)

        tool_call = self.store.tool_calls.update(
            tool_call.id,
            status=ToolCallStatus.FAILED,
            error_json={
                "code": "APPROVAL_REJECTED",
                "message": reason or "tool approval was rejected",
            },
            finished_at=utc_now(),
        )
        if tool_call is None:
            raise ToolExecutionError("failed to persist rejected tool call")
        self.store.events.append(
            tool_call.run_id,
            "approval_rejected",
            {"approval_id": approval_id, "reason": reason},
        )
        self._wait_for_input_after_rejection(tool_call, approval_id)
        self._save_checkpoint(tool_call, approval=updated)
        return self._outcome_for_call(tool_call, updated)

    async def _execute_call(
        self,
        tool: BaseTool,
        tool_call_id: str,
        *,
        start_attempt: int = 1,
    ) -> ToolGatewayOutcome:
        tool_call = self.store.tool_calls.get(tool_call_id)
        if tool_call is None:
            raise ToolExecutionError(f"tool call not found: {tool_call_id}")
        validated = tool.validate_args(tool_call.args_json)
        max_attempts = tool.metadata.max_retries + 1
        attempt = max(1, start_attempt)

        while attempt <= max_attempts:
            tool_call = self.store.tool_calls.update(
                tool_call.id,
                status=ToolCallStatus.EXECUTING,
                attempt=attempt,
            )
            if tool_call is None:
                raise ToolExecutionError("failed to mark tool call executing")
            self.store.events.append(
                tool_call.run_id,
                "tool_call.started",
                {
                    "tool_call_id": tool_call.id,
                    "tool_name": tool_call.tool_name,
                    "attempt": attempt,
                },
            )
            self._save_checkpoint(tool_call)
            try:
                result = await asyncio.wait_for(
                    tool.execute(validated),
                    timeout=tool.metadata.timeout_ms / 1000,
                )
            except asyncio.TimeoutError:
                timeout_error = ToolTimeoutError(
                    details={
                        "tool_name": tool.metadata.name,
                        "attempt": attempt,
                        "timeout_ms": tool.metadata.timeout_ms,
                    }
                )
                if self._can_retry(tool.metadata, attempt, max_attempts):
                    attempt += 1
                    self._record_retry(tool_call, timeout_error)
                    continue
                final_status = (
                    ToolCallStatus.FAILED
                    if tool.metadata.read_only
                    else ToolCallStatus.UNKNOWN
                )
                return self._fail_call(
                    tool_call,
                    final_status,
                    timeout_error,
                )
            except ToolError as exc:
                if (
                    exc.retryable
                    and tool.metadata.recovery_strategy
                    == RecoveryStrategy.RETRY
                    and self._can_retry(tool.metadata, attempt, max_attempts)
                ):
                    attempt += 1
                    self._record_retry(tool_call, exc)
                    continue
                return self._fail_call(
                    tool_call,
                    ToolCallStatus.FAILED,
                    exc,
                )
            except Exception as exc:
                execution_error = ToolExecutionError(str(exc))
                if (
                    tool.metadata.read_only
                    and self._can_retry(tool.metadata, attempt, max_attempts)
                ):
                    attempt += 1
                    self._record_retry(tool_call, execution_error)
                    continue
                return self._fail_call(
                    tool_call,
                    ToolCallStatus.FAILED,
                    execution_error,
                )

            try:
                evidence_refs = self._persist_evidence(
                    tool,
                    validated,
                    result,
                    tool_call,
                )
                updated = self.store.tool_calls.update(
                    tool_call.id,
                    status=ToolCallStatus.SUCCEEDED,
                    result_json={
                        "data": result.data,
                        "summary": result.summary,
                        "usage": result.usage,
                        "metadata": result.metadata,
                    },
                    evidence_refs_json=evidence_refs,
                    finished_at=utc_now(),
                )
            except Exception as exc:
                return self._fail_call(
                    tool_call,
                    ToolCallStatus.FAILED,
                    ToolExecutionError(str(exc)),
                )
            if updated is None:
                raise ToolExecutionError("failed to persist tool success")
            self.store.events.append(
                updated.run_id,
                "tool_call.succeeded",
                {
                    "tool_call_id": updated.id,
                    "attempt": updated.attempt,
                    "evidence_refs": evidence_refs,
                },
            )
            self._save_checkpoint(updated)
            return self._outcome_for_call(updated)

        raise ToolExecutionError("tool execution exhausted its attempt budget")

    def _persist_evidence(
        self,
        tool: BaseTool,
        args: BaseModel,
        result: ToolResult,
        tool_call: ToolCallRecord,
    ) -> list[str]:
        extractor = getattr(tool, "evidence_extractor", None)
        if extractor is None:
            return []
        drafts = extractor.extract(args, result)
        refs: list[str] = []
        for draft in drafts:
            record, _ = self.store.evidence.append_or_get(
                tool_call.run_id,
                draft.source_type,
                draft.excerpt,
                step_id=tool_call.step_id,
                tool_call_id=tool_call.id,
                paper_id=draft.paper_id,
                chunk_id=draft.chunk_id,
                page=draft.page,
                score=draft.score,
                graph_path=draft.graph_path,
            )
            refs.append(record.id)
        return refs

    def _fail_call(
        self,
        tool_call: ToolCallRecord,
        status: ToolCallStatus,
        error: ToolError,
    ) -> ToolGatewayOutcome:
        error_json = {
            "code": error.code,
            "message": error.message,
            "details": error.details,
            "retryable": error.retryable,
        }
        updated = self.store.tool_calls.update(
            tool_call.id,
            status=status,
            error_json=error_json,
            finished_at=utc_now(),
        )
        if updated is None:
            raise ToolExecutionError("failed to persist tool failure")
        event_type = (
            "tool_call.unknown"
            if status == ToolCallStatus.UNKNOWN
            else "tool_call.failed"
        )
        self.store.events.append(
            updated.run_id,
            event_type,
            {
                "tool_call_id": updated.id,
                "attempt": updated.attempt,
                "error": error_json,
            },
        )
        if status == ToolCallStatus.UNKNOWN:
            self._wait_for_input_after_unknown(updated)
        self._save_checkpoint(updated)
        return self._outcome_for_call(updated)

    def _request_approval(
        self,
        tool_call: ToolCallRecord,
        metadata: ToolMetadata,
    ) -> ToolGatewayOutcome:
        tool_call = self.store.tool_calls.update(
            tool_call.id,
            status=ToolCallStatus.AWAITING_APPROVAL,
        )
        if tool_call is None:
            raise ToolExecutionError("failed to mark tool call awaiting approval")
        approval = self.store.approvals.create(
            tool_call.run_id,
            tool_call.id,
        )
        tool_call = self.store.tool_calls.update(
            tool_call.id,
            approval_id=approval.id,
        )
        if tool_call is None:
            raise ToolExecutionError("failed to attach approval")
        self.store.events.append(
            tool_call.run_id,
            "approval_required",
            {
                "tool_call_id": tool_call.id,
                "approval_id": approval.id,
                "tool_name": metadata.name,
                "risk_level": metadata.risk_level.value,
            },
        )
        self._wait_for_approval(tool_call)
        self._save_checkpoint(tool_call, approval=approval)
        return self._outcome_for_call(tool_call, approval)

    def _record_retry(
        self,
        tool_call: ToolCallRecord,
        error: ToolError,
    ) -> None:
        self.store.events.append(
            tool_call.run_id,
            "tool_call.retrying",
            {
                "tool_call_id": tool_call.id,
                "next_attempt": tool_call.attempt + 1,
                "error": {
                    "code": error.code,
                    "message": error.message,
                },
            },
        )
        self._save_checkpoint(tool_call)

    @staticmethod
    def _can_retry(
        metadata: ToolMetadata,
        attempt: int,
        max_attempts: int,
    ) -> bool:
        if attempt >= max_attempts:
            return False
        return (
            metadata.read_only
            or metadata.recovery_strategy == RecoveryStrategy.RETRY
        )

    def _wait_for_approval(self, tool_call: ToolCallRecord) -> None:
        run = self.store.runs.get(tool_call.run_id)
        if run is not None and run.status == RunStatus.RUNNING:
            self.store.runs.transition(
                run.id,
                RunStatus.WAITING_APPROVAL,
                control_code="APPROVAL_REQUIRED",
                event_type="run.waiting_approval",
            )

    def _resume_run(self, run_id: str) -> None:
        run = self.store.runs.get(run_id)
        if run is not None and run.status == RunStatus.WAITING_APPROVAL:
            self.store.runs.transition(
                run.id,
                RunStatus.RUNNING,
                event_type="run.resumed",
            )

    def _wait_for_input_after_unknown(self, tool_call: ToolCallRecord) -> None:
        run = self.store.runs.get(tool_call.run_id)
        if run is not None and run.status == RunStatus.RUNNING:
            self.store.runs.transition(
                run.id,
                RunStatus.WAITING_FOR_INPUT,
                failure_code=FailureCode.RECOVERY_REQUIRED,
                control_code="WAITING_FOR_INPUT",
                event_type="run.waiting_for_input",
            )

    def _wait_for_input_after_rejection(
        self,
        tool_call: ToolCallRecord,
        approval_id: str,
    ) -> None:
        run = self.store.runs.get(tool_call.run_id)
        if run is not None and run.status == RunStatus.WAITING_APPROVAL:
            self.store.runs.transition(
                run.id,
                RunStatus.WAITING_FOR_INPUT,
                control_code="APPROVAL_REJECTED",
                event_type="run.waiting_for_input",
                event_payload={"approval_id": approval_id},
            )

    def _save_checkpoint(
        self,
        tool_call: ToolCallRecord,
        *,
        approval: ApprovalRecord | None = None,
    ) -> None:
        run = self.store.runs.get(tool_call.run_id)
        if run is None:
            return
        self.store.checkpoints.create(
            run.id,
            run.status,
            run.mode,
            {
                "current_step": tool_call.step_id,
                "pending_tool_calls": [
                    {
                        "tool_call_id": tool_call.id,
                        "status": tool_call.status.value,
                        "attempt": tool_call.attempt,
                    }
                ],
                "approval_context": (
                    approval.model_dump(mode="json")
                    if approval is not None
                    else None
                ),
                "idempotency": {
                    "action_id": tool_call.action_id,
                    "idempotency_key": tool_call.idempotency_key,
                },
                "usage": {},
            },
        )

    def _outcome_for_call(
        self,
        tool_call: ToolCallRecord,
        approval: ApprovalRecord | None = None,
    ) -> ToolGatewayOutcome:
        if approval is None and tool_call.approval_id is not None:
            approval = self.store.approvals.get(tool_call.approval_id)
        result_data = None
        if tool_call.result_json is not None:
            result_data = tool_call.result_json.get("data")
        return ToolGatewayOutcome(
            status=tool_call.status,
            tool_call=tool_call,
            approval=approval,
            data=result_data,
        )
