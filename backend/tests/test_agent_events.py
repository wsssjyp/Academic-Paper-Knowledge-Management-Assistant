import sqlite3

import pytest

from app.models.agent import RunStatus


def test_events_are_append_only_with_monotonic_sequence(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)

    appended = [
        agent_store.events.append(run.id, "step.started", {"index": index})
        for index in range(3)
    ]

    assert [event.seq for event in appended] == [1, 2, 3]
    assert [event.seq for event in agent_store.events.list_after(run.id, 1)] == [
        2,
        3,
    ]
    assert not hasattr(agent_store.events, "update")
    assert not hasattr(agent_store.events, "delete")


def test_run_transition_and_event_are_atomic(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)

    paused = agent_store.runs.transition(
        run.id,
        RunStatus.PAUSED,
        event_type="run.paused",
        event_payload={"reason": "user"},
    )

    assert paused.status == RunStatus.PAUSED
    events = agent_store.events.list_after(run.id)
    assert [(event.seq, event.event_type) for event in events] == [
        (1, "run.paused"),
    ]

    agent_store.runs.transition(run.id, RunStatus.RUNNING)
    agent_store.runs.transition(run.id, RunStatus.SUCCEEDED)
    before = len(agent_store.events.list_after(run.id))

    with pytest.raises(ValueError, match="invalid run transition"):
        agent_store.runs.transition(
            run.id,
            RunStatus.RUNNING,
            event_type="run.started",
        )

    assert len(agent_store.events.list_after(run.id)) == before


def test_evidence_is_append_only_and_deduplicated(agent_store):
    conversation = agent_store.conversations.create()
    turn = agent_store.turns.create(conversation.id, "user")
    job = agent_store.jobs.create(conversation.id, turn.id)
    run = agent_store.runs.create(job.id, turn.id)

    first = agent_store.evidence.append(
        run.id,
        "vector",
        "Retrieved chunk",
        paper_id="paper-1",
        chunk_id="chunk-1",
        page=2,
        score=0.91,
        graph_path=["Paper:paper-1", "Method:method-1"],
    )
    second = agent_store.evidence.append(
        run.id,
        "neo4j",
        "Graph fact",
        paper_id="paper-1",
        graph_path=["Paper:paper-1", "Direction:direction-1"],
    )

    assert first.seq == 1
    assert second.seq == 2
    assert first.graph_path == ["Paper:paper-1", "Method:method-1"]
    assert not hasattr(agent_store.evidence, "update")
    assert not hasattr(agent_store.evidence, "delete")

    with pytest.raises(sqlite3.IntegrityError):
        agent_store.evidence.append(
            run.id,
            "vector",
            "Retrieved chunk",
            paper_id="paper-1",
            chunk_id="chunk-1",
            page=2,
        )
