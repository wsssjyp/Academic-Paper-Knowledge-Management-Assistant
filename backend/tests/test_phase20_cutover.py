"""Maintenance safety and bounded deletion using explicit fake dependencies."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.maintenance import phase20_cutover as cutover


def configuration(**changes):
    return SimpleNamespace(**{
        "accept_new_runs": False, "enable_workers": False,
        "postgres_url": "postgresql+asyncpg://user:password@localhost:5432/test",
        "postgres_schema": "app", "langgraph_schema": "langgraph",
        "agent_run_stream": "agent-runs", "agent_run_consumer_group": "agent-workers", **changes,
    })


def proof(**changes):
    return {"admission_paused": True, "workers_stopped": True, "sandbox_processes_isolated": True,
        "verified_at": datetime.now(timezone.utc).isoformat(), "admission_evidence": "API deployments stopped",
        "workers_evidence": "Worker replicas zero and no local processes",
        "sandbox_evidence": "Management provider list confirms legacy instances absent",
        "sandbox_scope": "all_legacy", **changes}


def manifest(**changes):
    return cutover.seal_manifest({"format": cutover.FORMAT,
        "database_identity": cutover.database_identity(configuration()),
        "threads": [{"id": "old-thread", "user_id": "owner", "graph_version": "legacy"}],
        "runs": [{"id": "old-run", "thread_id": "old-thread", "user_id": "owner", "status": "cancelled", "project_id": "project"}],
        "checkpoint_threads": ["old-run", "old-thread"], "memory_update_job_ids": [], **changes,
    })


def session_rows(*batches):
    result = lambda rows: SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))
    return SimpleNamespace(execute=AsyncMock(side_effect=[result(batch) for batch in batches]),
        scalar=AsyncMock(return_value=0), flush=AsyncMock())


@pytest.mark.parametrize("changes", [
    {"workers_stopped": False}, {"sandbox_processes_isolated": False},
    {"sandbox_evidence": ""}, {"sandbox_scope": "one_project"},
    {"verified_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()},
])
def test_maintenance_requires_recent_concrete_shutdown_and_isolation_proof(changes):
    with pytest.raises(cutover.UnsafeCutover):
        cutover.assert_maintenance(proof(**changes), config=configuration())


@pytest.mark.parametrize("changes", [{"accept_new_runs": True}, {"enable_workers": True}])
def test_local_flags_cannot_allow_cutover_while_admission_or_workers_enabled(changes):
    with pytest.raises(cutover.UnsafeCutover):
        cutover.assert_maintenance(proof(), config=configuration(**changes))


def test_manifest_digest_and_checkpoint_scope_are_enforced():
    valid = manifest()
    cutover.validate_manifest(valid)
    valid["checkpoint_threads"].append("new-thread")
    with pytest.raises(cutover.UnsafeCutover, match="digest"):
        cutover.validate_manifest(valid)
    forged = manifest(checkpoint_threads=["new-thread", "old-run", "old-thread"])
    with pytest.raises(cutover.UnsafeCutover, match="Checkpoint scope"):
        cutover.validate_manifest(forged)


@pytest.mark.asyncio
async def test_dry_run_contains_fixed_ids_and_counts_without_conversation_content():
    thread = SimpleNamespace(id="old-thread", user_id="owner", graph_version="legacy", active_run_id=None)
    run = SimpleNamespace(id="old-run", thread_id="old-thread", user_id="owner", status="cancelled",
        input_json={"project_id": "project", "goal": "PRIVATE RAW CONVERSATION"})
    job = SimpleNamespace(id="legacy-job")
    session = session_rows([thread], [run], [], [job])
    store = SimpleNamespace(aget=AsyncMock(return_value=None))
    result = await cutover.build_manifest(session, store, proof(), config=configuration())
    cutover.validate_manifest(result)
    assert result["checkpoint_threads"] == ["old-run", "old-thread"]
    assert result["memory_update_job_ids"] == ["legacy-job"]
    assert "PRIVATE RAW CONVERSATION" not in cutover._canonical(result)
    assert "workspace_candidates" in result["preserved"]
    assert not any("DELETE" in str(call.args[0]) for call in session.execute.call_args_list)


@pytest.mark.asyncio
async def test_nonterminal_legacy_run_prevents_dry_run():
    thread = SimpleNamespace(id="old-thread", user_id="owner", graph_version="legacy", active_run_id=None)
    run = SimpleNamespace(status="waiting_for_approval")
    session = session_rows([thread], [run])
    store = SimpleNamespace(aget=AsyncMock())
    with pytest.raises(cutover.UnsafeCutover, match="terminated"):
        await cutover.build_manifest(session, store, proof(), config=configuration())
    store.aget.assert_not_called()


@pytest.mark.parametrize("state", ["active", "unknown", "quarantined", "warm"])
@pytest.mark.asyncio
async def test_any_associated_sandbox_reservation_blocks_cleanup(state):
    store = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(value={
        "instance": {"run_id": "old-run", "user_id": "owner", "state": state},
    })))
    with pytest.raises(cutover.UnsafeCutover, match="reservation"):
        await cutover.inspect_sandbox(store, manifest()["runs"])


@pytest.mark.asyncio
async def test_new_run_after_manifest_generation_prevents_cleanup():
    thread = SimpleNamespace(id="old-thread", user_id="owner", graph_version="legacy", active_run_id=None)
    added = SimpleNamespace(id="added", thread_id="old-thread", user_id="owner", status="cancelled")
    with pytest.raises(cutover.UnsafeCutover, match="scope changed"):
        await cutover.assert_fixed_scope(session_rows([thread], [added]), manifest())


@pytest.mark.asyncio
async def test_only_exact_legacy_redis_entries_are_acked_and_deleted():
    old = ("1-0", {"payload": '{"run_id":"old-run"}'})
    new = ("2-0", {"payload": '{"run_id":"new-run"}'})
    malformed = ("3-0", {"payload": "bad-json"})
    client = SimpleNamespace(xrange=AsyncMock(side_effect=[[old, new, malformed], [old], []]),
        xack=AsyncMock(), xdel=AsyncMock(return_value=1))
    assert await cutover.clean_queue(client, stream="runs", group="workers", run_ids={"old-run"}) == 1
    client.xack.assert_awaited_once_with("runs", "workers", "1-0")
    client.xdel.assert_awaited_once_with("runs", "1-0")


@pytest.mark.asyncio
async def test_store_cleanup_preserves_user_global_profile_and_project_work_notes():
    namespace = ("sandbox", "operations", "owner", "old-run")
    operation = SimpleNamespace(namespace=namespace, key="operation")
    store = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(value={})), adelete=AsyncMock(),
        asearch=AsyncMock(side_effect=[[operation], []]))
    assert await cutover.clear_scoped_store(store, manifest()) == 4
    deleted = [call.args for call in store.adelete.call_args_list]
    assert (("owner", "memory", "thread", "old-thread"), "summary") in deleted
    assert (("owner", "memory", "suggestions", "old-thread"), "items") in deleted
    assert (namespace, "operation") in deleted
    assert not any("global" in parts or "files" in parts for parts, key in deleted)


@pytest.mark.asyncio
async def test_apply_refuses_memory_fallback_before_deletion():
    resources = SimpleNamespace(backend="memory", checkpointer=SimpleNamespace(adelete_thread=AsyncMock()))
    with pytest.raises(cutover.UnsafeCutover, match="persistent"):
        await cutover.apply_manifest(SimpleNamespace(), resources, object(), manifest(), proof(), config=configuration())
    resources.checkpointer.adelete_thread.assert_not_called()


@pytest.mark.asyncio
async def test_apply_deletes_only_scoped_metadata_and_preserves_workspace_bodies(monkeypatch):
    monkeypatch.setattr(cutover, "assert_fixed_scope", AsyncMock())
    store = SimpleNamespace(aget=AsyncMock(return_value=None), adelete=AsyncMock(), asearch=AsyncMock(return_value=[]))
    resources = SimpleNamespace(backend="postgres", store=store,
        checkpointer=SimpleNamespace(adelete_thread=AsyncMock()))
    client = SimpleNamespace(xrange=AsyncMock(return_value=[]))
    session = SimpleNamespace(execute=AsyncMock(), flush=AsyncMock())
    report = await cutover.apply_manifest(session, resources, client, manifest(), proof(), config=configuration())
    assert report["threads"] == 1
    assert [call.args[0] for call in resources.checkpointer.adelete_thread.call_args_list] == ["old-run", "old-thread"]
    sql = [str(call.args[0].compile(dialect=postgresql.dialect())) for call in session.execute.call_args_list]
    assert any("DELETE FROM app.memory_update_jobs" in statement for statement in sql)
    assert any("DELETE FROM app.tool_approvals" in statement for statement in sql)
    assert any("DELETE FROM app.threads" in statement for statement in sql)
    assert not any("DELETE FROM app.workspace_versions" in statement or "DELETE FROM app.workspace_candidates" in statement
        or "DELETE FROM app.papers" in statement for statement in sql)
