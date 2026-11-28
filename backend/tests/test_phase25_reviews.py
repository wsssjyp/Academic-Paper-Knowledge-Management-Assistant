"""Exercise production review logic with an explicitly injected SQL-session double."""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.agent.subagents import durable
from app.reliability.errors import classify
from app.services.crosspaper_evidence import INCREMENTAL_V2
from app.models.orm import Run
from app.models.subtask import AgentSubtask


@pytest.fixture
def review_store(monkeypatch):
    parent = SimpleNamespace(id="parent", user_id="user", status="running")
    rows = {}

    class Session:
        async def scalar(self, query):
            if query.column_descriptions[0]["entity"] is Run:
                return parent if query.compile().params["id_1"] == parent.id else None
            params = query.compile().params
            row = rows.get(params["id_1"])
            return row if row and row.parent_run_id == params["parent_run_id_1"] else None

        async def scalars(self, query):
            return SimpleNamespace(all=lambda: list(rows.values()))

        def add(self, row):
            assert row.id not in rows
            rows[row.id] = row

        async def flush(self):
            pass

    @asynccontextmanager
    async def scope():
        yield Session()

    monkeypatch.setattr(durable, "session_scope", scope)
    initial = AgentSubtask(id="child", parent_run_id="parent", tool_call_id="dispatch",
        user_id="user", project_id="project", thread_id="thread", status="completed",
        checkpoint_ns="subagent:child", output_dir="/tasks/parent/child/output", attempts=1,
        deadline=durable.now() + timedelta(seconds=300), result={"handoff": {"status": "completed"},
            "evidence": [{"id": "paper-1"}]}, payload={"role": "writer", "goal": "write",
            "revision_round": 0, "allowed_tools": ["file_read", "file_write"],
            "authorization": {"task_authorized": False}, "context": "verified context",
            "input_evidence": [{"id": "paper-1"}], "acceptance_criteria": ["cite evidence"],
            "skill_pins": [{"name": "academic-writing", "version": "1", "sha256": "abc",
                "content": "private pinned instructions"}]})
    rows[initial.id] = initial
    return durable.SQLSubtaskRepository(), rows, parent


@pytest.mark.asyncio
async def test_revision_is_atomic_independent_and_preserves_inputs(review_store):
    repository, rows, _ = review_store
    original = deepcopy(rows["child"].payload)
    reviewed = await repository.review("parent", "child", "revision_requested", "Add a citation", "review-1")
    revision_id = str(uuid5(NAMESPACE_URL, "parent:review-1:child"))
    revision = rows[revision_id]
    assert reviewed["result"]["review"]["revision_id"] == revision_id
    assert reviewed["result"]["evidence"] == [{"id": "paper-1"}]
    assert reviewed["result"]["handoff"] == {"status": "completed"}
    assert rows["child"].payload == original
    assert revision.payload == {**original, "revision_round": 1, "revision_of": "child",
        "review_feedback": ["Add a citation"]}
    assert revision.payload["skill_pins"] is not rows["child"].payload["skill_pins"]
    assert revision.checkpoint_ns == f"subagent:{revision_id}"
    assert revision.output_dir == f"/tasks/parent/{revision_id}/output"
    assert revision.deadline == rows["child"].deadline
    assert revision.status == "queued"
    assert (await repository.review("parent", "child", "revision_requested", "Add a citation", "review-1")) == reviewed
    assert len(rows) == 2
    with pytest.raises(ValueError, match="different arguments"):
        await repository.review("parent", "child", "revision_requested", "Different feedback", "review-1")


@pytest.mark.asyncio
async def test_two_revision_limit_and_feedback_accumulation(review_store):
    repository, rows, _ = review_store
    task_id = "child"
    for round_number in (1, 2):
        result = await repository.review("parent", task_id, "revision_requested", f"fix {round_number}", f"review-{round_number}")
        task_id = result["result"]["review"]["revision_id"]
        rows[task_id].status = "completed"
        rows[task_id].result = {"handoff": {"status": "completed"}}
    assert rows[task_id].payload["review_feedback"] == ["fix 1", "fix 2"]
    with pytest.raises(ValueError, match="limit"):
        await repository.review("parent", task_id, "revision_requested", "again", "review-3")
    assert len(rows) == 3
    accepted = await repository.review("parent", task_id, "accepted", "All checks passed", "accept")
    assert accepted["result"]["review"]["round"] == 2
    with pytest.raises(ValueError, match="already final"):
        await repository.review("parent", task_id, "blocked", "changed mind", "other")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "cancelled", "timed_out", "unknown", "needs_input"])
async def test_unsafe_and_incomplete_results_only_allow_blocked(review_store, status):
    repository, rows, _ = review_store
    row = rows["child"]
    if status == "needs_input":
        row.result["handoff"]["status"] = "needs_input"
    else:
        row.status = status
    for decision in ("accepted", "revision_requested"):
        with pytest.raises(ValueError, match="only be blocked"):
            await repository.review("parent", "child", decision, "feedback", decision)
    assert len(rows) == 1
    assert (await repository.review("parent", "child", "blocked", "User input required", "block"))["result"]["review"]["status"] == "blocked"


@pytest.mark.asyncio
async def test_review_is_scoped_to_active_parent_and_terminal_child(review_store):
    repository, rows, parent = review_store
    with pytest.raises(ValueError, match="Parent Run"):
        await repository.review("other-parent", "child", "accepted", "ok", "review")
    parent.status = "completed"
    with pytest.raises(ValueError, match="Parent Run"):
        await repository.review("parent", "child", "accepted", "ok", "review")
    parent.status = "running"
    rows["child"].parent_run_id = "another-parent"
    with pytest.raises(ValueError, match="belong"):
        await repository.review("parent", "child", "accepted", "ok", "review")
    rows["child"].parent_run_id = "parent"
    rows["child"].status = "running"
    with pytest.raises(ValueError, match="terminal"):
        await repository.review("parent", "child", "accepted", "ok", "review")


@pytest.mark.asyncio
async def test_scheduler_projects_metadata_and_emits_distinct_review_event(review_store):
    repository, rows, _ = review_store
    events = []
    async def emit(kind, payload):
        events.append((kind, payload))
    scheduler = durable.DurableSubtaskScheduler(None, repository, emit)
    await scheduler.event(durable.snapshot(rows["child"]))
    result = await scheduler.review("parent", "child", "accepted", "Evidence checked", "accept")
    assert result["role"] == "writer" and result["goal"] == "write"
    assert result["skill_versions"] == [{"name": "academic-writing", "version": "1", "sha256": "abc"}]
    assert "private pinned instructions" not in str(result)
    assert events[0][1]["event_key"] != events[1][1]["event_key"]
    assert result["review"]["status"] == "accepted"
    legacy = durable.snapshot(rows["child"])
    legacy.update(payload={}, result={})
    assert scheduler.public(legacy)["review"] == {"status": "pending", "round": 0}


@pytest.mark.asyncio
async def test_revision_scheduler_publishes_both_tasks_and_rejects_identity_reuse(review_store):
    repository, rows, _ = review_store
    events = []
    async def emit(kind, payload):
        events.append(payload)
    scheduler = durable.DurableSubtaskScheduler(None, repository, emit)
    original = await scheduler.review("parent", "child", "revision_requested", "Fix citation", "revise")
    revision_id = original["review"]["revision_id"]
    assert [item["id"] for item in events] == ["child", revision_id]
    assert events[1]["status"] == "queued"
    rows[revision_id].status = "completed"
    with pytest.raises(ValueError, match="different arguments"):
        await scheduler.review("parent", revision_id, "accepted", "checked", "revise")


@pytest.mark.asyncio
async def test_expired_budget_prevents_new_revision_but_not_review(review_store):
    repository, rows, _ = review_store
    rows["child"].deadline = durable.now() - timedelta(seconds=1)
    with pytest.raises(ValueError, match="expired"):
        await repository.review("parent", "child", "revision_requested", "fix", "revise")
    assert len(rows) == 1 and "review" not in rows["child"].result
    assert (await repository.review("parent", "child", "accepted", "checked", "accept"))["result"]["review"]["status"] == "accepted"


@pytest.mark.asyncio
async def test_closed_original_review_is_recoverable_and_revision_keeps_original_scope(review_store):
    repository, rows, _ = review_store
    row = rows["child"]
    row.payload.update(role="researcher", crosspaper_strategy=INCREMENTAL_V2)
    scope = {"question": "Original question", "needs": [{"fact": "Definition", "query": "definition"}]}
    row.result["crosspaper_plan"] = scope
    with pytest.raises(durable.SubtaskControlError) as outside:
        await repository.review("parent", "child", "revision_requested", "Optional detail", "wrong",
                                unresolved_need_ids=[2])
    assert classify(outside.value).code == "subtask_review_scope"
    first = await repository.review("parent", "child", "revision_requested", "Definition evidence", "review-1",
                                   unresolved_need_ids=[1])
    successor = first["result"]["review"]["revision_id"]
    assert rows[successor].payload["crosspaper_required_plan"] == scope
    with pytest.raises(durable.SubtaskControlError, match=successor) as stale:
        await repository.review("parent", "child", "revision_requested", "Still missing", "review-2",
                                unresolved_need_ids=[1])
    error = classify(stale.value)
    assert (error.code, error.category, error.outcome) == ("subtask_review_closed", "validation", "not_started")
    assert len(rows) == 2
