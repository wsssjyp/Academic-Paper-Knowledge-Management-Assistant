import sqlite3

import pytest

from app.models.agent import RunStatus


def test_checkpoint_versioning_and_recovery_payload(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id, mode="plan_execute")

    first_payload = {
        "plan_id": "plan-1",
        "current_step": "step-1",
        "pending_tool_calls": [],
        "usage": {"tokens": 12},
    }
    first = agent_store.checkpoints.create(
        run.id,
        RunStatus.RUNNING,
        "plan_execute",
        first_payload,
    )
    first_payload["current_step"] = "mutated-after-write"

    second = agent_store.checkpoints.create(
        run.id,
        RunStatus.WAITING_FOR_INPUT,
        "plan_execute",
        {
            "plan_id": "plan-1",
            "current_step": "step-2",
            "pending_tool_calls": [{"tool_call_id": "call-1"}],
            "approval_context": None,
            "idempotency": {"action_id": "action-1"},
            "evidence_refs": ["evidence-1"],
        },
    )

    assert first.version == 1
    assert first.payload_json["current_step"] == "step-1"
    assert second.version == 2
    assert agent_store.checkpoints.get_latest(run.id) == second
    assert [item.version for item in agent_store.checkpoints.list_by_run(run.id)] == [
        1,
        2,
    ]

    restored = agent_store.checkpoints.get_latest(run.id)
    assert restored.status == RunStatus.WAITING_FOR_INPUT
    assert restored.payload_json["pending_tool_calls"] == [
        {"tool_call_id": "call-1"}
    ]
    assert set(restored.payload_json) == {
        "plan_id",
        "current_step",
        "pending_tool_calls",
        "approval_context",
        "idempotency",
        "evidence_refs",
    }


def test_checkpoint_version_is_unique_per_run(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)

    agent_store.checkpoints.create(
        run.id,
        RunStatus.RUNNING,
        "fixed",
        {"value": 1},
    )

    with pytest.raises(sqlite3.IntegrityError):
        agent_store.checkpoints.create(
            run.id,
            RunStatus.RUNNING,
            "fixed",
            {"value": 2},
            version=1,
        )
