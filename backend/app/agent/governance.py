"""Tool governance, budgets, retries, and loop protection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from langgraph.errors import GraphInterrupt

from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolSpec
from app.agent.events import EventSink, InMemoryEventSink
from app.mcp_tools.contracts import MCPUnavailable
from app.agent.progress import tool_progress
from app.reliability.errors import BudgetExceeded, ErrorDetail, ReliabilityError, classify, validation_detail
from app.reliability.retry import call_scope, remaining, record_attempt, wait_retry


class Receipt(BaseModel):
    """Canonical result attached to a ToolMessage."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    tool_name: str
    status: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    error_detail: ErrorDetail | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    started_at: datetime
    finished_at: datetime


@dataclass
class RunBudget:
    """Hard execution limits enforced by code rather than prompt instructions."""

    max_steps: int = settings.agent_max_steps
    max_iterations: int = settings.agent_max_iterations
    max_tool_calls: int = settings.agent_max_tool_calls
    max_time_ms: int = settings.agent_max_time_ms
    max_tokens: int | None = settings.agent_max_tokens
    max_cost: float | None = settings.agent_max_cost
    started_at: float = field(default_factory=time.monotonic)
    steps: int = 0
    iterations: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost: float = 0.0
    validation_errors: int = 0
    transport_attempts: int = 0

    def check(self) -> None:
        for dimension, used in (("steps", self.steps), ("iterations", self.iterations),
                ("tool_calls", self.tool_calls),
                ("time_ms", (time.monotonic() - self.started_at) * 1000),
                ("tokens", self.tokens), ("cost", self.cost)):
            limit = getattr(self, "max_" + dimension)
            if limit is not None and used > limit:
                raise BudgetExceeded(dimension, limit=limit, used=used)

    def add_tokens(self, value: int) -> None:
        self.tokens += max(0, value)
        self.check()


class LoopDetector:
    """Detect repeated tool call signatures within a bounded window."""

    def __init__(self, window: int = 6, repeat_limit: int = 2) -> None:
        self._window = window
        self._repeat_limit = repeat_limit
        self._signatures: list[str] = []

    def record(self, tool_name: str, arguments: dict[str, Any]) -> None:
        payload = json.dumps(arguments, sort_keys=True, default=str)
        signature = hashlib.sha256(
            f"{tool_name}:{payload}".encode("utf-8")
        ).hexdigest()
        self._signatures.append(signature)
        self._signatures = self._signatures[-self._window :]
        if self._signatures.count(signature) > self._repeat_limit:
            raise RuntimeError(f"repeated tool call detected: {tool_name}")


class Governance:
    """Single execution boundary for every capability call."""

    def __init__(
        self,
        *,
        events: EventSink | None = None,
        budget: RunBudget | None = None,
        max_retries: int = 1,
    ) -> None:
        self.events = events or InMemoryEventSink()
        self.budget = budget or RunBudget()
        self.max_retries = max_retries
        self.ledger = None
        self.invocation_id = ""
        self.loop_detector = LoopDetector()
        self._idempotent_results: dict[str, Receipt] = {}

    async def invalid_arguments(self, spec, arguments, context, exc=None, *, invalid_json=False,
                                counted=False) -> Receipt:
        if not counted:
            self.budget.tool_calls += 1
        self.budget.check()
        self.budget.validation_errors += 1
        if self.budget.validation_errors > settings.tool_argument_corrections:
            raise ReliabilityError("argument_corrections_exhausted")
        detail = validation_detail(exc, invalid_json=invalid_json)
        now = datetime.now(timezone.utc)
        receipt = Receipt(tool_name=spec.name, status="error", arguments={}, error=detail.message,
            error_detail=detail, started_at=now, finished_at=now)
        await self.events.emit("tool.finished", {**receipt.model_dump(mode="json"),
            "tool_call_id": context.tool_call_id, "duration_ms": 0})
        return receipt

    async def execute(
        self,
        spec: ToolSpec,
        arguments: dict[str, Any],
        context: ToolContext,
        *,
        approved: bool = False,
    ) -> Receipt:
        self.budget.tool_calls += 1
        self.budget.check()
        reservation = await self.ledger.reserve("tool:" + context.run_id + ":" + context.tool_call_id,
                                                kind="tool") if self.ledger else None
        return await self._execute_admitted(spec, arguments, context, approved=approved, reservation=reservation)

    @asynccontextmanager
    async def prepare_execution(self, spec, arguments, context, *, approved=False, keep_model_calls=0):
        """Reserve once before dispatch, including for an ordered parallel batch."""
        if self.budget.tool_calls >= self.budget.max_tool_calls:
            raise BudgetExceeded("tool_calls", limit=self.budget.max_tool_calls, used=self.budget.tool_calls + 1)
        self.budget.check()
        reservation = None
        if self.ledger:
            kwargs = {"keep_model_calls": keep_model_calls} if keep_model_calls else {}
            reservation = await self.ledger.reserve("tool:" + context.run_id + ":" + context.tool_call_id,
                                                    kind="tool", **kwargs)
        self.budget.tool_calls += 1
        completed = False

        async def call():
            nonlocal completed
            result = await self._execute_admitted(spec, arguments, context, approved=approved, reservation=reservation)
            completed = True
            return result

        try:
            yield call
        finally:
            if reservation and not completed:
                await self.ledger.mark_unknown(reservation)

    async def _execute_admitted(self, spec, arguments, context, *, approved, reservation):
        try:
            args_model = spec.args_schema.model_validate(arguments)
        except ValidationError as exc:
            if reservation:
                await self.ledger.settle(reservation, {"total_tokens": 0})
            return await self.invalid_arguments(spec, arguments, context, exc, counted=True)
        # A bounded wait can legitimately repeat while another worker progresses.
        # It still consumes the same Run's tool-call and wall-clock budgets.
        if not (spec.read_only and spec.name == "wait_subagents"):
            try:
                self.loop_detector.record(spec.name, arguments)
            except RuntimeError:
                if reservation:
                    await self.ledger.settle(reservation, {"total_tokens": 0})
                raise

        if spec.requires_approval and not approved:
            if reservation:
                await self.ledger.settle(reservation, {"total_tokens": 0})
            raise PermissionError(f"approval required for tool: {spec.name}")

        idempotency_key = self._idempotency_key(spec, arguments)
        reuse_result = spec.idempotent if spec.cache_results is None else spec.cache_results
        if reuse_result and idempotency_key in self._idempotent_results:
            cached = self._idempotent_results[idempotency_key]
            await self.events.emit(
                "tool.cache_hit",
                {"tool_name": spec.name, "tool_call_id": context.tool_call_id,
                 "receipt_id": cached.id, "status": cached.status, "duration_ms": 0,
                 **tool_progress(spec.name, arguments, cached.output)},
            )
            if reservation:
                await self.ledger.settle(reservation, {"total_tokens": 0})
            return cached

        started_at = datetime.now(timezone.utc)
        await self.events.emit(
            "tool.started",
            {"tool_name": spec.name, "tool_call_id": context.tool_call_id,
             "arguments": args_model.model_dump(), "status": "running",
             **tool_progress(spec.name, arguments)},
        )
        error: Exception | None = None
        output: dict[str, Any] = {}
        retries = 0 if spec.remote or not spec.retryable or not spec.read_only else self.max_retries
        async def on_attempt(value):
            self.budget.transport_attempts += 1
            if context.record_attempt:
                await context.record_attempt(value)
            await self.events.emit("tool.attempt", {"tool_name": spec.name,
                "tool_call_id": context.tool_call_id, "attempt": value})
        seconds = min(spec.timeout_seconds,
            self.budget.max_time_ms / 1000 - (time.monotonic() - self.budget.started_at))
        async def on_retry(payload):
            await self.events.emit("tool.retry", {"tool_name": spec.name,
                "tool_call_id": context.tool_call_id, "status": "retrying", **payload})
        with call_scope(seconds, attempts=context.attempts_used, on_attempt=on_attempt, on_retry=on_retry, new_call=True):
            for attempt in range(retries + 1):
                try:
                    if not spec.remote:
                        await record_attempt()
                    if reservation:
                        async with self.ledger.execution_timeout(reservation, remaining(), may_mutate=not spec.read_only):
                            output = await asyncio.wait_for(spec.handler(args_model, context), timeout=remaining())
                    else:
                        output = await asyncio.wait_for(spec.handler(args_model, context), timeout=remaining())
                    error = None
                    break
                except asyncio.CancelledError:
                    if reservation:
                        await self.ledger.mark_unknown(reservation)
                    await self.events.emit("tool.cancelled", {"tool_name": spec.name,
                        "tool_call_id": context.tool_call_id, "status": "cancelled",
                        "duration_ms": int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
                        **tool_progress(spec.name, arguments)})
                    raise
                except Exception as exc:
                    if isinstance(exc, MCPUnavailable):
                        if reservation:
                            await self.ledger.mark_unknown(reservation)
                        await self.events.emit("tool.failed", {"tool_name": spec.name,
                            "tool_call_id": context.tool_call_id, "status": "error",
                            "error_detail": classify(exc).model_dump(mode="json"),
                            "duration_ms": int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
                            **tool_progress(spec.name, arguments)})
                        raise
                    if isinstance(exc, GraphInterrupt):
                        if reservation:
                            await self.ledger.mark_unknown(reservation)
                        raise
                    error = exc
                    if spec.name == "workspace_compile":
                        from app.workspaces.compilation import CompilationExecutionError
                        if isinstance(exc, CompilationExecutionError):
                            output = exc.compilation_result
                    detail = classify(exc)
                    if detail.category == "internal":
                        logging.getLogger(__name__).exception("tool failure run=%s child=%s tool=%s call=%s",
                            context.run_id, context.subtask_id, spec.name, context.tool_call_id)
                    if attempt < retries and detail.retryable:
                        await wait_retry(exc, attempt)
                    else:
                        break

        finished_at = datetime.now(timezone.utc)
        evidence_ids = [
            str(item.get("id"))
            for item in output.get("evidence", [])
            if isinstance(item, dict) and item.get("id")
        ]
        receipt = Receipt(
            tool_name=spec.name,
            status="ok" if error is None else "error",
            arguments=args_model.model_dump(),
            output=output,
            error=((str(error) or (f"Tool {spec.name} timed out after {spec.timeout_seconds:g}s; "
                   "the result may be unknown; do not automatically replay the operation"
                   if isinstance(error, TimeoutError) else type(error).__name__)) if error else None),
            evidence_ids=evidence_ids,
            error_detail=classify(error) if error else None,
            started_at=started_at,
            finished_at=finished_at,
        )
        if error and not spec.read_only and (receipt.error_detail.retryable or
                "workspace" in spec.tags and receipt.error_detail.category == "internal"):
            receipt.error_detail = classify(ReliabilityError("unknown_result"))
        if error and spec.name != "workspace_compile":
            receipt.error = receipt.error_detail.message
        if reuse_result and error is None:
            self._idempotent_results[idempotency_key] = receipt
        await self.events.emit(
            "tool.finished",
            {**receipt.model_dump(mode="json"), "tool_call_id": context.tool_call_id,
             "duration_ms": int((finished_at - started_at).total_seconds() * 1000),
             **tool_progress(spec.name, arguments, output)},
        )
        if reservation:
            if error is not None and (isinstance(error, (TimeoutError, BudgetExceeded)) or receipt.error_detail.outcome == "unknown"):
                await self.ledger.mark_unknown(reservation)
            else:
                await self.ledger.settle(reservation, {"total_tokens": 0})
        return receipt

    @staticmethod
    def _idempotency_key(spec: ToolSpec, arguments: dict[str, Any]) -> str:
        raw = json.dumps(arguments, sort_keys=True, default=str)
        return hashlib.sha256(f"{spec.name}:{raw}".encode("utf-8")).hexdigest()

