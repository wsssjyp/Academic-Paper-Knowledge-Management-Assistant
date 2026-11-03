"""Central Run rules and authority collection; real transactions are opt-in PG tests."""
from dataclasses import replace, FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from app.agent.state.definitions import (GRAPH_VERSION, RUN_TRANSITIONS, RunStatus, RunEvent,
    RunTransitionFacts, RunTransitionConflict, resolve_run_transition)
from app.agent.state import lifecycle
from app.models.orm import Run, Thread
from app.repositories.conversation import ConversationRepository


def valid_facts():
    return RunTransitionFacts(True, True, active_matches=True, active_available=True,
        queue_first=True, queue_unblocked=True, checkpoint_matches=True,
        interrupt_matches=True, approvals_resolved=True, initial_input_committed=False, budget_adjustment_valid=True)


@pytest.mark.parametrize("rule", RUN_TRANSITIONS)
def test_every_explicit_transition(rule):
    assert resolve_run_transition(rule.source, rule.event, valid_facts()) is rule


@pytest.mark.parametrize("source", [None, *(status.value for status in RunStatus)])
@pytest.mark.parametrize("event", list(RunEvent))
def test_undeclared_transitions_are_rejected(source, event):
    declared = any(rule.source == source and rule.event == event for rule in RUN_TRANSITIONS)
    if not declared:
        with pytest.raises(RunTransitionConflict):
            resolve_run_transition(source, event, valid_facts())


@pytest.mark.parametrize("source,event,field,value", [
    (None, RunEvent.CREATE, "owner_matches", False),
    ("queued", RunEvent.CLAIM, "active_available", False),
    ("queued", RunEvent.CLAIM, "queue_first", False),
    ("queued", RunEvent.CLAIM, "queue_unblocked", False),
    ("running", RunEvent.COMPLETE, "active_matches", False),
    ("running", RunEvent.CONTINUE, "unknown_operations", True),
    ("running", RunEvent.REQUEUE, "initial_input_committed", True),
    ("waiting_for_input", RunEvent.RESUME_INPUT, "checkpoint_matches", False),
    ("waiting_for_input", RunEvent.RESUME_INPUT, "interrupt_matches", False),
    ("waiting_for_approval", RunEvent.RESUME_APPROVAL, "approvals_resolved", False),
    ("waiting_for_approval", RunEvent.RESUME_APPROVAL, "owner_matches", False),
    ("waiting_for_approval", RunEvent.RESUME_APPROVAL, "unknown_operations", True),
    ("running", RunEvent.COMPLETE, "unknown_operations", True),
])
def test_required_guard_rejects_without_fallthrough(source, event, field, value):
    with pytest.raises(RunTransitionConflict):
        resolve_run_transition(source, event, replace(valid_facts(), **{field: value}))


def test_facts_are_immutable_and_terminal_idempotence_is_specific():
    facts = valid_facts()
    with pytest.raises(FrozenInstanceError):
        facts.owner_matches = False
    assert resolve_run_transition("completed", RunEvent.COMPLETE, facts).idempotent
    assert resolve_run_transition("cancelled", RunEvent.CANCEL, facts).idempotent
    with pytest.raises(RunTransitionConflict):
        resolve_run_transition("completed", RunEvent.CANCEL, facts)


def test_old_graph_can_only_be_interrupted_by_explicit_maintenance_event():
    facts = replace(valid_facts(), graph_matches=False, maintenance_graph_matches=True)
    assert resolve_run_transition("running", RunEvent.MAINTENANCE_INTERRUPT, facts).target == "interrupted"
    with pytest.raises(RunTransitionConflict):
        resolve_run_transition("running", RunEvent.CONTINUE, facts)
    with pytest.raises(RunTransitionConflict):
        resolve_run_transition("running", RunEvent.MAINTENANCE_INTERRUPT,
            replace(facts, maintenance_graph_matches=False))


def records(items):
    return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: items))


def authority(monkeypatch, *, status="queued", active=None, first="r", blocker=None, operations=()):
    thread = Thread(id="t", user_id="u", graph_version=GRAPH_VERSION, active_run_id=active)
    run = Run(id="r", thread_id="t", user_id="u", status=status, lifecycle_revision=1,
              input_json={}, state_json={}, checkpoint_id=None)
    monkeypatch.setattr(lifecycle, "lock_run", AsyncMock(return_value=(thread, run)))
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[first, blocker]),
        execute=AsyncMock(side_effect=[records(operations), records([])]), flush=AsyncMock())
    audit = AsyncMock()
    monkeypatch.setattr(lifecycle.event_repository, "append", audit)
    return session, thread, run, audit


@pytest.mark.asyncio
@pytest.mark.parametrize("status,event", [
    ("queued", RunEvent.CLAIM), ("running", RunEvent.CONTINUE),
    ("running", RunEvent.COMPLETE), ("running", RunEvent.REQUEUE),
])
async def test_durable_write_claim_blocks_run_recovery(monkeypatch, status, event):
    session, _, run, audit = authority(monkeypatch, status=status, active="r",
        operations=[SimpleNamespace(status="executing")])
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", event, user_id="u")
    assert run.status == status
    audit.assert_not_called()


@pytest.mark.asyncio
async def test_claim_writes_binding_revision_and_audit_in_same_session(monkeypatch):
    session, thread, run, audit = authority(monkeypatch)
    result = await lifecycle.transition_run(session, "r", RunEvent.CLAIM, user_id="u")
    assert result is run and run.status == "running" and thread.active_run_id == "r"
    assert run.lifecycle_revision == 2
    assert audit.call_args.args[:3] == (session, "r", "run.lifecycle")
    assert audit.call_args.args[3] == {"old_status": "queued", "new_status": "running", "trigger": "claim", "revision": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{"user_id": "other"}, {}])
async def test_failed_guard_keeps_original_state_and_no_audit(monkeypatch, kwargs):
    session, thread, run, audit = authority(monkeypatch, first="earlier")
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", RunEvent.CLAIM, **kwargs)
    assert run.status == "queued" and run.lifecycle_revision == 1 and thread.active_run_id is None
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_creation_has_revision_one_and_initialization_audit(monkeypatch):
    session = SimpleNamespace(flush=AsyncMock())
    thread = Thread(user_id="u", graph_version=GRAPH_VERSION)
    run = Run(id="r", user_id="u", lifecycle_revision=0)
    audit = AsyncMock()
    monkeypatch.setattr(lifecycle.event_repository, "append", audit)
    await lifecycle.initialize_run(session, thread, run)
    assert run.status == "queued" and run.lifecycle_revision == 1
    assert audit.call_args.args[3]["old_status"] is None


@pytest.mark.asyncio
async def test_recovery_rechecks_running_state_under_lock(monkeypatch):
    session, thread, run, audit = authority(monkeypatch, status="completed", active="r")
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", RunEvent.REQUEUE,
            observer=AsyncMock(return_value=lifecycle.CheckpointObservation(None, None)))
    assert run.status == "completed" and run.lifecycle_revision == 1
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_operation_and_missing_workspace_observation_block_completion(monkeypatch):
    session, _, run, audit = authority(monkeypatch, status="running", active="r",
        operations=[SimpleNamespace(id="op", status="unknown")])
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", RunEvent.COMPLETE)
    assert run.status == "running"
    audit.assert_not_awaited()
    session, _, run, audit = authority(monkeypatch, status="running", active="r")
    run.input_json = {"task_type": "write"}
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", RunEvent.COMPLETE)


@pytest.mark.asyncio
async def test_checkpoint_interrupt_binding_is_rechecked(monkeypatch):
    session, _, run, audit = authority(monkeypatch, status="waiting_for_input", active="r")
    run.checkpoint_id = "cp"
    run.state_json = {"interrupt": {"interrupt_id": "i"}}
    with pytest.raises(RunTransitionConflict):
        await lifecycle.transition_run(session, "r", RunEvent.RESUME_INPUT, user_id="u",
            observer=AsyncMock(return_value=lifecycle.CheckpointObservation("r", "new", ("i",))),
            expected_checkpoint_id="cp", expected_interrupt_id="i")
    assert run.status == "waiting_for_input"
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_idempotent_completion_does_not_write_metadata_or_second_audit(monkeypatch):
    session, _, run, audit = authority(monkeypatch, status="completed", active=None)
    await lifecycle.transition_run(session, "r", RunEvent.COMPLETE)
    assert run.lifecycle_revision == 1
    audit.assert_not_awaited()


def test_metadata_update_no_longer_accepts_status():
    import inspect
    assert "status" not in inspect.signature(ConversationRepository.update_run).parameters


@pytest.mark.asyncio
async def test_execution_conflict_does_not_force_failed(monkeypatch):
    from contextlib import asynccontextmanager
    from app.agent.runtime import run_manager as module
    run = SimpleNamespace(id="r", thread_id="t", user_id="u", status="queued", state_json={})
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(module.conversation_repository, "get_run_for_update", AsyncMock(return_value=run))
    monkeypatch.setattr(module.conversation_repository, "get_thread",
        AsyncMock(return_value=SimpleNamespace(graph_version=GRAPH_VERSION)))
    monkeypatch.setattr(module.conversation_repository, "claim_run",
        AsyncMock(side_effect=RunTransitionConflict("checkpoint version mismatch")))
    update, transition = AsyncMock(), AsyncMock()
    monkeypatch.setattr(module.conversation_repository, "update_run", update)
    monkeypatch.setattr(module.conversation_repository, "transition_run", transition)
    manager = module.RunManager(SimpleNamespace())
    with pytest.raises(RunTransitionConflict):
        await manager._execute_locked("r")
    update.assert_not_awaited()
    transition.assert_not_awaited()
    assert run.status == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_version,checkpoint_invalid", [("phase20-v1", False), (GRAPH_VERSION, True)])
async def test_delivery_rejects_legacy_thread_or_checkpoint_without_writes(monkeypatch, thread_version, checkpoint_invalid):
    from contextlib import asynccontextmanager
    from app.agent.runtime import run_manager as module
    run = SimpleNamespace(id="r", thread_id="t", status="completed", delivered_at=None,
        delivery_status="pending", state_json={}, output_json={})
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(module.conversation_repository, "get_run_for_update", AsyncMock(return_value=run))
    monkeypatch.setattr(module.conversation_repository, "get_thread",
        AsyncMock(return_value=SimpleNamespace(graph_version=thread_version)))
    update, release = AsyncMock(), AsyncMock()
    monkeypatch.setattr(module.conversation_repository, "update_run", update)
    monkeypatch.setattr(module.conversation_repository, "release_run", release)
    graph = SimpleNamespace(aget_state=AsyncMock(), aupdate_state=AsyncMock())
    guard = AsyncMock(side_effect=RunTransitionConflict("Old or missing checkpoint version"))
    runtime = SimpleNamespace(graph=graph, _config=lambda _: {}, _check_checkpoint_version=guard)
    manager = module.RunManager(runtime)
    monkeypatch.setattr(manager, "_runtime_for", lambda _: runtime)
    with pytest.raises(RunTransitionConflict):
        await manager.mark_delivered("r")
    graph.aget_state.assert_not_awaited()
    graph.aupdate_state.assert_not_awaited()
    update.assert_not_awaited()
    release.assert_not_awaited()
    assert run.delivery_status == "pending"


@pytest.mark.asyncio
async def test_pending_delivery_scan_filters_graph_generation():
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    await ConversationRepository().list_undelivered_runs(session)
    sql = str(session.execute.call_args.args[0])
    assert "graph_version" in sql and "JOIN" in sql


def test_runtime_clone_preserves_graph_kind(monkeypatch):
    from app.agent.runtime import run_manager as module
    runtime = SimpleNamespace(model=object(), tools=object(), checkpointer=object(), store=object(),
        middleware=[], allowed_tools=None, graph_kind="main")
    constructor = __import__("unittest.mock", fromlist=["Mock"]).Mock(return_value=SimpleNamespace())
    monkeypatch.setattr(module, "AgentRuntime", constructor)
    module.RunManager(runtime)._runtime_for("r")
    assert constructor.call_args.kwargs["graph_kind"] == "main"
