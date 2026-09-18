"""REST and SSE API for the autonomous Agent runtime."""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse

from app.agent.gateway import ToolExecutionError
from app.agent.orchestrator import agent_orchestrator
from app.models.agent import (
    ControlCode,
    RunStatus,
    TurnType,
)
from app.models.agent_api import (
    AgentApprovalDecisionRequest,
    AgentConversationCreateRequest,
    AgentConversationDetail,
    AgentRunCreateRequest,
    AgentRunDetail,
)
from app.repositories.agent import agent_store
from app.services.agent_events import (
    parse_last_event_id,
    stream_run_events,
)
from app.services.agent_worker import agent_worker


router = APIRouter(prefix="/api/agent", tags=["agent"])


def _run_detail(run_id: str) -> AgentRunDetail:
    run = agent_store.runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    job = agent_store.jobs.get(run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    conversation = agent_store.conversations.get(job.conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    plan = agent_store.plans.get(run.plan_id) if run.plan_id else None
    steps = (
        agent_store.steps.list_by_plan(plan.id)
        if plan is not None
        else []
    )
    events = agent_store.events.list_after(run.id)
    checkpoint = agent_store.checkpoints.get_latest(run.id)
    return AgentRunDetail(
        run=run,
        conversation=conversation,
        job=job,
        plan=plan,
        steps=steps,
        tool_calls=agent_store.tool_calls.list_by_run(run.id),
        approvals=agent_store.approvals.list_by_run(run.id),
        evidence=agent_store.evidence.list_by_run(run.id),
        answer=(
            checkpoint.payload_json.get("answer")
            if checkpoint is not None
            and isinstance(checkpoint.payload_json.get("answer"), dict)
            else None
        ),
        latest_event_seq=events[-1].seq if events else 0,
    )


def _enqueue_run(run_id: str) -> None:
    try:
        agent_worker.enqueue_run(run_id)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail="agent worker is not running",
        ) from exc


@router.post("/conversations")
async def create_conversation(
    payload: AgentConversationCreateRequest,
) -> AgentConversationDetail:
    conversation = agent_store.conversations.create(
        legacy_thread_id=payload.legacy_thread_id,
    )
    return AgentConversationDetail(conversation=conversation)


@router.get("/conversations")
async def list_conversations() -> list[AgentConversationDetail]:
    output: list[AgentConversationDetail] = []
    for conversation in agent_store.conversations.list():
        runs = []
        for job in agent_store.jobs.list_by_conversation(conversation.id):
            runs.extend(agent_store.runs.list_by_job(job.id))
        output.append(
            AgentConversationDetail(
                conversation=conversation,
                runs=runs,
            )
        )
    return output


@router.get(
    "/conversations/{conversation_id}",
    response_model=AgentConversationDetail,
)
async def get_conversation(conversation_id: str) -> AgentConversationDetail:
    conversation = agent_store.conversations.get(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    jobs = agent_store.jobs.list_by_conversation(conversation_id)
    run_records = []
    for job in jobs:
        run_records.extend(agent_store.runs.list_by_job(job.id))
    return AgentConversationDetail(
        conversation=conversation,
        runs=run_records,
    )


@router.post("/runs", response_model=AgentRunDetail)
async def create_run(payload: AgentRunCreateRequest) -> AgentRunDetail:
    if payload.conversation_id is not None:
        conversation = agent_store.conversations.get(payload.conversation_id)
        if conversation is None:
            raise HTTPException(
                status_code=404,
                detail="conversation not found",
            )
    else:
        conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(
        conversation.id,
        TurnType.USER.value,
        payload.goal,
    )
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(
        job.id,
        turn.id,
        mode=payload.mode,
    )
    _enqueue_run(run.id)
    return _run_detail(run.id)


@router.get("/runs/{run_id}", response_model=AgentRunDetail)
async def get_run(run_id: str) -> AgentRunDetail:
    return _run_detail(run_id)


@router.post("/runs/{run_id}/resume", response_model=AgentRunDetail)
async def resume_run(run_id: str) -> AgentRunDetail:
    run = agent_store.runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status == RunStatus.WAITING_APPROVAL:
        return _run_detail(run_id)
    if run.status in {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    }:
        raise HTTPException(
            status_code=409,
            detail="terminal runs cannot be resumed; retry instead",
        )
    _enqueue_run(run_id)
    return _run_detail(run_id)


@router.post("/runs/{run_id}/cancel", response_model=AgentRunDetail)
async def cancel_run(run_id: str) -> AgentRunDetail:
    run = agent_store.runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status not in {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    }:
        agent_store.runs.transition(
            run_id,
            RunStatus.CANCELLED,
            control_code=ControlCode.CANCELLED,
            event_type="run.cancelled",
        )
    return _run_detail(run_id)


@router.post("/runs/{run_id}/retry", response_model=AgentRunDetail)
async def retry_run(run_id: str) -> AgentRunDetail:
    run = agent_store.runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    job = agent_store.jobs.get(run.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if run.status == RunStatus.WAITING_FOR_INPUT:
        _enqueue_run(run.id)
        return _run_detail(run.id)
    new_job = agent_store.jobs.create(job.conversation_id, run.root_turn_id)
    new_run = agent_store.runs.create(
        new_job.id,
        run.root_turn_id,
        mode=run.mode,
    )
    _enqueue_run(new_run.id)
    return _run_detail(new_run.id)


@router.post(
    "/runs/{run_id}/approvals/{approval_id}",
    response_model=AgentRunDetail,
)
async def decide_approval(
    run_id: str,
    approval_id: str,
    payload: AgentApprovalDecisionRequest,
) -> AgentRunDetail:
    approval = agent_store.approvals.get(approval_id)
    if approval is None or approval.run_id != run_id:
        raise HTTPException(status_code=404, detail="approval not found")
    try:
        await agent_orchestrator.gateway.decide_approval(
            approval_id,
            approved=payload.approved,
            actor_id="user",
            reason=payload.reason,
        )
    except ToolExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if payload.approved:
        _enqueue_run(run_id)
    return _run_detail(run_id)


@router.get("/runs/{run_id}/events")
async def get_run_events(
    run_id: str,
    after_seq: int = 0,
    last_event_id: str | None = Header(
        default=None,
        alias="Last-Event-ID",
    ),
):
    if agent_store.runs.get(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    replay_from = max(after_seq, parse_last_event_id(last_event_id))
    return StreamingResponse(
        stream_run_events(
            run_id,
            after_seq=replay_from,
            store=agent_store,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
