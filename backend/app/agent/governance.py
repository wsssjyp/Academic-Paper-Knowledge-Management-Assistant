"""Tool governance, budgets, retries, and loop protection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from langgraph.errors import GraphInterrupt

from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolSpec
from app.agent.events import EventSink, InMemoryEventSink
from app.mcp_tools.contracts import MCPUnavailable
from app.agent.progress import tool_progress


class Receipt(BaseModel):
    """Canonical result attached to a ToolMessage."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    tool_name: str
    status: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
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
    max_tokens: int = settings.agent_max_tokens
    max_cost: float = settings.agent_max_cost
    started_at: float = field(default_factory=time.monotonic)
    steps: int = 0
    iterations: int = 0
    tool_calls: int = 0
    tokens: int = 0
    cost: float = 0.0

    def check(self) -> None:
        if self.steps > self.max_steps:
            raise RuntimeError("run exceeded max_steps")
        if self.iterations > self.max_iterations:
            raise RuntimeError("run exceeded max_iterations")
        if self.tool_calls > self.max_tool_calls:
            raise RuntimeError("run exceeded max_tool_calls")
        if (time.monotonic() - self.started_at) * 1000 > self.max_time_ms:
            raise RuntimeError("run exceeded max_time_ms")
        if self.tokens > self.max_tokens:
            raise RuntimeError("run exceeded max_tokens")
        if self.cost > self.max_cost:
            raise RuntimeError("run exceeded max_cost")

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
        self.loop_detector = LoopDetector()
        self._idempotent_results: dict[str, Receipt] = {}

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
        # A bounded wait can legitimately repeat while another worker progresses.
        # It still consumes the same Run's tool-call and wall-clock budgets.
        if not (spec.read_only and spec.name == "wait_subagents"):
            self.loop_detector.record(spec.name, arguments)

        if spec.requires_approval and not approved:
            raise PermissionError(f"approval required for tool: {spec.name}")

        idempotency_key = self._idempotency_key(spec, arguments)
        if spec.idempotent and idempotency_key in self._idempotent_results:
            cached = self._idempotent_results[idempotency_key]
            await self.events.emit(
                "tool.cache_hit",
                {"tool_name": spec.name, "tool_call_id": context.tool_call_id,
                 "receipt_id": cached.id, "status": cached.status, "duration_ms": 0,
                 **tool_progress(spec.name, arguments, cached.output)},
            )
            return cached

        args_model = spec.args_schema.model_validate(arguments)
        started_at = datetime.now(timezone.utc)
        await self.events.emit(
            "tool.started",
            {"tool_name": spec.name, "tool_call_id": context.tool_call_id,
             "arguments": args_model.model_dump(), "status": "running",
             **tool_progress(spec.name, arguments)},
        )
        error: Exception | None = None
        output: dict[str, Any] = {}
        retries = 0 if spec.remote or not spec.retryable else self.max_retries
        for attempt in range(retries + 1):
            try:
                output = await asyncio.wait_for(
                    spec.handler(args_model, context),
                    timeout=spec.timeout_seconds,
                )
                error = None
                break
            except asyncio.CancelledError:
                await self.events.emit("tool.cancelled", {"tool_name": spec.name,
                    "tool_call_id": context.tool_call_id, "status": "cancelled",
                    "duration_ms": int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
                    **tool_progress(spec.name, arguments)})
                raise
            except Exception as exc:
                if isinstance(exc, MCPUnavailable):
                    await self.events.emit("tool.failed", {"tool_name": spec.name,
                        "tool_call_id": context.tool_call_id, "status": "error",
                        "duration_ms": int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000),
                        **tool_progress(spec.name, arguments)})
                    raise
                if isinstance(exc, GraphInterrupt):
                    raise
                error = exc
                if spec.name == "workspace_compile":
                    from app.workspaces.compilation import CompilationExecutionError
                    if isinstance(exc, CompilationExecutionError):
                        output = exc.compilation_result
                if attempt < retries:
                    await self.events.emit(
                        "tool.retry",
                        {
                            "tool_name": spec.name,
                            "tool_call_id": context.tool_call_id,
                            "attempt": attempt + 1,
                            "error": str(exc),
                        },
                    )
                    await asyncio.sleep(min(0.25 * (2**attempt), 2.0))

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
            started_at=started_at,
            finished_at=finished_at,
        )
        if spec.idempotent and error is None:
            self._idempotent_results[idempotency_key] = receipt
        await self.events.emit(
            "tool.finished",
            {**receipt.model_dump(mode="json"), "tool_call_id": context.tool_call_id,
             "duration_ms": int((finished_at - started_at).total_seconds() * 1000),
             **tool_progress(spec.name, arguments, output)},
        )
        return receipt

    @staticmethod
    def _idempotency_key(spec: ToolSpec, arguments: dict[str, Any]) -> str:
        raw = json.dumps(arguments, sort_keys=True, default=str)
        return hashlib.sha256(f"{spec.name}:{raw}".encode("utf-8")).hexdigest()

