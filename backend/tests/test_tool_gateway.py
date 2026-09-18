import asyncio

import pytest

from app.agent.gateway import ToolGateway, ToolPolicy
from app.agent.tools.base import (
    BaseTool,
    IdempotencyStrategy,
    RecoveryStrategy,
    ToolMetadata,
    ToolPermissionError,
    ToolRateLimitError,
    ToolResult,
    ToolRiskLevel,
    ToolValidationError,
)
from app.agent.tools.registry import ToolRegistry
from app.models.agent import (
    ApprovalStatus,
    ControlCode,
    RunStatus,
    ToolCallStatus,
)
from app.services.agent_worker import AgentRunWorker

from pydantic import BaseModel, Field


class ValueArgs(BaseModel):
    value: str = Field(min_length=1)


def create_context(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)
    plan = agent_store.plans.create(turn.id)
    step = agent_store.steps.create(
        plan.id,
        "action-1",
        "echo",
    )
    return run, step


class EchoTool(BaseTool[ValueArgs]):
    metadata = ToolMetadata(
        name="echo",
        description="Return the input value.",
        args_model=ValueArgs,
        read_only=True,
        side_effect=False,
        risk_level=ToolRiskLevel.LOW,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        max_retries=1,
    )

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, args: ValueArgs) -> ToolResult:
        self.calls += 1
        return ToolResult(data={"value": args.value}, summary="echoed")


class ApprovalTool(BaseTool[ValueArgs]):
    metadata = ToolMetadata(
        name="approval_echo",
        description="Approval-gated echo.",
        args_model=ValueArgs,
        read_only=False,
        side_effect=True,
        risk_level=ToolRiskLevel.MEDIUM,
        requires_approval=True,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RECONCILE,
        max_retries=0,
    )

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, args: ValueArgs) -> ToolResult:
        self.calls += 1
        return ToolResult(data={"value": args.value}, summary="approved")


class FlakyTool(BaseTool[ValueArgs]):
    metadata = ToolMetadata(
        name="flaky",
        description="Fail once then succeed.",
        args_model=ValueArgs,
        read_only=True,
        side_effect=False,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        max_retries=2,
    )

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, args: ValueArgs) -> ToolResult:
        self.calls += 1
        if self.calls == 1:
            from app.agent.tools.base import ToolExecutionError

            raise ToolExecutionError("first attempt failed")
        return ToolResult(data={"value": args.value}, summary="recovered")


class TimeoutTool(BaseTool[ValueArgs]):
    metadata = ToolMetadata(
        name="timeout",
        description="Never completes before its deadline.",
        args_model=ValueArgs,
        read_only=False,
        side_effect=True,
        risk_level=ToolRiskLevel.MEDIUM,
        requires_approval=False,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RECONCILE,
        timeout_ms=10,
        max_retries=0,
    )

    async def execute(self, args: ValueArgs) -> ToolResult:
        await asyncio.sleep(0.1)
        return ToolResult(data={"value": args.value})


class RateLimitedTool(EchoTool):
    metadata = ToolMetadata(
        name="rate_limited",
        description="Only one call per window.",
        args_model=ValueArgs,
        read_only=True,
        side_effect=False,
        idempotency_strategy=IdempotencyStrategy.ACTION_ID,
        recovery_strategy=RecoveryStrategy.RETRY,
        rate_limit={
            "window_seconds": 60,
            "max_calls": 1,
            "scope": "tool",
        },
    )


@pytest.mark.asyncio
async def test_gateway_validates_policy_and_idempotency(agent_store):
    echo = EchoTool()
    registry = ToolRegistry([echo])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    with pytest.raises(ToolValidationError):
        await gateway.execute(
            run.id,
            step.id,
            "echo",
            {"value": ""},
        )

    denied = ToolGateway(
        agent_store,
        registry,
        ToolPolicy(policy_allowlist={"other"}),
    )
    with pytest.raises(ToolPermissionError):
        await denied.execute(run.id, step.id, "echo", {"value": "x"})

    first = await gateway.execute(run.id, step.id, "echo", {"value": "x"})
    second = await gateway.execute(run.id, step.id, "echo", {"value": "x"})

    assert first.status == ToolCallStatus.SUCCEEDED
    assert second.tool_call.id == first.tool_call.id
    assert first.tool_call.idempotency_key == second.tool_call.idempotency_key
    assert echo.calls == 1
    assert [event.event_type for event in agent_store.events.list_after(run.id)] == [
        "tool_call.started",
        "tool_call.succeeded",
    ]


@pytest.mark.asyncio
async def test_gateway_enforces_metadata_rate_limit(agent_store):
    registry = ToolRegistry([RateLimitedTool()])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    await gateway.execute(run.id, step.id, "rate_limited", {"value": "one"})
    with pytest.raises(ToolRateLimitError):
        await gateway.execute(
            run.id,
            step.id,
            "rate_limited",
            {"value": "two"},
        )


@pytest.mark.asyncio
async def test_gateway_approval_blocks_then_resumes(agent_store):
    tool = ApprovalTool()
    registry = ToolRegistry([tool])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    pending = await gateway.execute(
        run.id,
        step.id,
        "approval_echo",
        {"value": "approved"},
    )

    assert pending.status == ToolCallStatus.AWAITING_APPROVAL
    assert pending.approval.status == ApprovalStatus.PENDING
    assert tool.calls == 0
    assert agent_store.runs.get(run.id).status == RunStatus.WAITING_APPROVAL

    approved = await gateway.decide_approval(
        pending.approval.id,
        approved=True,
        actor_id="user-1",
    )
    assert approved.status == ToolCallStatus.SUCCEEDED
    assert approved.approval.status == ApprovalStatus.APPROVED
    assert tool.calls == 1
    assert agent_store.runs.get(run.id).status == RunStatus.RUNNING


@pytest.mark.asyncio
async def test_gateway_rejection_never_executes(agent_store):
    tool = ApprovalTool()
    registry = ToolRegistry([tool])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    pending = await gateway.execute(
        run.id,
        step.id,
        "approval_echo",
        {"value": "rejected"},
    )
    rejected = await gateway.decide_approval(
        pending.approval.id,
        approved=False,
        reason="not allowed",
    )

    assert rejected.status == ToolCallStatus.FAILED
    assert tool.calls == 0
    run = agent_store.runs.get(run.id)
    assert run.status == RunStatus.WAITING_FOR_INPUT
    assert run.control_code == ControlCode.APPROVAL_REJECTED


@pytest.mark.asyncio
async def test_gateway_explicit_retry_keeps_idempotency_key(agent_store):
    tool = FlakyTool()
    registry = ToolRegistry([tool])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    first = await gateway.execute(run.id, step.id, "flaky", {"value": "x"})
    assert first.status == ToolCallStatus.FAILED

    retried = await gateway.retry(first.tool_call.id)
    assert retried.status == ToolCallStatus.SUCCEEDED
    assert retried.tool_call.id == first.tool_call.id
    assert retried.tool_call.idempotency_key == first.tool_call.idempotency_key
    assert retried.tool_call.attempt == 2
    assert tool.calls == 2


@pytest.mark.asyncio
async def test_side_effect_timeout_becomes_unknown_and_waits(agent_store):
    tool = TimeoutTool()
    registry = ToolRegistry([tool])
    run, step = create_context(agent_store)
    gateway = ToolGateway(agent_store, registry)

    pending = await gateway.execute(
        run.id,
        step.id,
        "timeout",
        {"value": "x"},
    )
    assert pending.status == ToolCallStatus.AWAITING_APPROVAL

    outcome = await gateway.decide_approval(
        pending.approval.id,
        approved=True,
    )

    assert outcome.status == ToolCallStatus.UNKNOWN
    assert agent_store.runs.get(run.id).status == RunStatus.WAITING_FOR_INPUT
    event_types = [
        event.event_type for event in agent_store.events.list_after(run.id)
    ]
    assert "tool_call.unknown" in event_types
    assert event_types[-1] == "run.waiting_for_input"
