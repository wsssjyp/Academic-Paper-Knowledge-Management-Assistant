import sqlite3

import pytest

from app.models.agent import (
    ApprovalStatus,
    FailureCode,
    JobStatus,
    MemoryScopeType,
    PlanStatus,
    RunStatus,
    StepStatus,
    ToolCallStatus,
)


def test_agent_repository_crud_and_relationships(agent_store):
    conversation = agent_store.conversations.create(legacy_thread_id="legacy-1")
    turn = agent_store.turns.create(
        conversation.id,
        "user",
        content="Compare retrieval methods",
    )
    job = agent_store.jobs.create(conversation.id, turn.id)

    assert job.status == JobStatus.QUEUED
    assert agent_store.turns.list_by_conversation(conversation.id) == [turn]

    run = agent_store.runs.create(job.id, turn.id, mode="plan_execute")
    plan = agent_store.plans.create(
        turn.id,
        mode="plan_execute",
        summary="Retrieve and compare",
        expected_outcome="Grounded comparison",
        estimated_steps=2,
    )
    run = agent_store.runs.attach_plan(run.id, plan.id, plan.version)
    step = agent_store.steps.create(
        plan.id,
        "retrieve-papers",
        "qdrant_hybrid_search",
        args_json={"query": "retrieval"},
        status=StepStatus.READY,
    )
    tool_call = agent_store.tool_calls.create(
        run.id,
        step.id,
        step.action_id,
        step.tool_name,
        args_json=step.args_json,
    )
    approval = agent_store.approvals.create(run.id, tool_call.id)
    tool_call = agent_store.tool_calls.update(
        tool_call.id,
        approval_id=approval.id,
    )
    memory = agent_store.memory.commit(
        MemoryScopeType.THREAD,
        conversation.id,
        {"research_direction": "retrieval"},
        ["turn-1"],
    )

    assert run is not None and run.plan_id == plan.id
    assert agent_store.jobs.get(job.id).status == JobStatus.RUNNING
    assert tool_call.approval_id == approval.id
    assert agent_store.approvals.get(approval.id).status == ApprovalStatus.PENDING
    assert memory.version == 1
    assert agent_store.memory.get_latest(
        MemoryScopeType.THREAD,
        conversation.id,
    ) == memory

    assert agent_store.plans.finish(plan.id, PlanStatus.SUCCEEDED).status == (
        PlanStatus.SUCCEEDED
    )


def test_agent_run_state_machine_and_job_derivation(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)

    paused = agent_store.runs.transition(run.id, RunStatus.PAUSED)
    assert paused.status == RunStatus.PAUSED
    assert agent_store.jobs.get(job.id).status == JobStatus.RUNNING

    resumed = agent_store.runs.transition(run.id, RunStatus.RUNNING)
    assert resumed.status == RunStatus.RUNNING

    succeeded = agent_store.runs.transition(
        run.id,
        RunStatus.SUCCEEDED,
        event_type="run.succeeded",
    )
    assert succeeded.status == RunStatus.SUCCEEDED
    assert agent_store.jobs.get(job.id).status == JobStatus.SUCCEEDED
    assert succeeded.finished_at is not None

    with pytest.raises(ValueError, match="invalid run transition"):
        agent_store.runs.transition(run.id, RunStatus.RUNNING)

    assert agent_store.events.list_after(run.id) == [
        event
        for event in agent_store.events.list_after(run.id)
        if event.event_type == "run.succeeded"
    ]


def test_agent_constraints_and_legacy_store_isolation(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)
    plan = agent_store.plans.create(turn.id)
    step = agent_store.steps.create(plan.id, "action-1", "paper_read")

    with pytest.raises(sqlite3.IntegrityError):
        agent_store.turns.create("missing-conversation", "user")

    with pytest.raises(sqlite3.IntegrityError):
        agent_store.steps.create(plan.id, "action-1", "other_tool")

    with pytest.raises(sqlite3.IntegrityError):
        agent_store.tool_calls.create(
            run.id,
            step.id,
            "action-1",
            "paper_read",
            idempotency_key="same-key",
        )
        agent_store.tool_calls.create(
            run.id,
            step.id,
            "action-1",
            "paper_read",
            idempotency_key="same-key",
        )

    with sqlite3.connect(agent_store.db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert "threads" not in tables
    assert "messages" not in tables
    assert {
        "conversations",
        "turns",
        "jobs",
        "runs",
        "plans",
        "steps",
        "tool_calls",
        "approvals",
        "checkpoints",
        "agent_events",
        "evidence",
        "memory_versions",
    }.issubset(tables)


def test_tool_call_status_and_failure_codes(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)
    plan = agent_store.plans.create(turn.id)
    step = agent_store.steps.create(plan.id, "action-1", "paper_read")

    call = agent_store.tool_calls.create(
        run.id,
        step.id,
        "action-1",
        "paper_read",
    )
    updated = agent_store.tool_calls.update(
        call.id,
        status=ToolCallStatus.SUCCEEDED,
        result_json={"pages": [1, 2]},
        evidence_refs_json=["evidence-1"],
    )

    assert updated.status == ToolCallStatus.SUCCEEDED
    assert updated.result_json == {"pages": [1, 2]}
    assert updated.evidence_refs_json == ["evidence-1"]

    failed = agent_store.runs.transition(
        run.id,
        RunStatus.FAILED,
        failure_code=FailureCode.TOOL_EXECUTION_ERROR,
    )
    assert failed.failure_code == FailureCode.TOOL_EXECUTION_ERROR
