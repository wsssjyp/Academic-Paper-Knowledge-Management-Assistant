"""Fixed local maintenance scope, preservation and resumable failure checks."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.maintenance import phase21_cutover as cutover


def config(tmp_path, **changes):
    return SimpleNamespace(**{"accept_new_runs": False, "enable_workers": False,
        "postgres_url": "postgresql+asyncpg://test:test@127.0.0.1:25432/phase21_test",
        "postgres_schema": "app", "langgraph_schema": "langgraph",
        "artifact_dir": str(tmp_path / "artifacts"), "agent_run_stream": "runs",
        "agent_run_consumer_group": "workers", **changes})


def proof(**changes):
    return {"admission_paused": True, "workers_stopped": True, "sandbox_processes_isolated": True,
        "verified_at": datetime.now(timezone.utc).isoformat(), "admission_evidence": "API stopped",
        "workers_evidence": "No workers", "sandbox_evidence": "No sandbox reservations",
        "sandbox_scope": "all_legacy", "deployment_scope": "local_acceptance", **changes}


def manifest(cfg, **changes):
    return cutover.previous.seal_manifest({"format": cutover.FORMAT,
        "database_identity": cutover.previous.database_identity(cfg), "observed_database_identity": "observed",
        "artifact_root": str(Path(cfg.artifact_dir).resolve()),
        "threads": [{"id": "t1", "user_id": "u1", "graph_version": "legacy"},
            {"id": "t2", "user_id": "u2", "graph_version": "phase20-v1"}],
        "runs": [{"id": "r1", "thread_id": "t1", "user_id": "u1", "status": "completed", "project_id": "p1"}],
        "checkpoint_threads": ["r1", "t1", "t2"], "memory_update_job_ids": ["j1"],
        "memory_documents": [{"id": "d1", "user_id": "u1", "project_id": "p1",
            "path": "/memories/projects/p1/achievement.md", "revision": 1, "content_hash": "hash"},
            {"id": "overview", "user_id": "u1", "project_id": None,
                "path": "/memories/achievement.md", "revision": 1, "content_hash": "hash"}],
        "memory_revisions": [{"id": "v1", "document_id": "d1", "revision": 1, "content_hash": "hash", "status": "committed"}],
        "memory_jobs": [{"id": "j1", "user_id": "u1", "project_id": "p1", "status": "pending"}],
        "store_files": [], "tool_journals": [], "sandbox_journals": [], "compile_counters": [], "artifacts": [], **changes})


@pytest.mark.parametrize("changes", [
    {"postgres_url": "postgresql+asyncpg://test:test@remote/test"},
    {"postgres_url": "postgresql+asyncpg://test:test@localhost/test?host=remote"},
    {"accept_new_runs": True}, {"enable_workers": True},
])
def test_only_stopped_local_deployments_allowed(tmp_path, changes):
    with pytest.raises(cutover.UnsafeCutover):
        cutover.assert_maintenance(proof(), config=config(tmp_path, **changes))


def test_local_deployment_scope_is_required(tmp_path):
    with pytest.raises(cutover.UnsafeCutover, match="local development"):
        cutover.assert_maintenance(proof(deployment_scope="production"), config=config(tmp_path))


def test_manifest_accepts_only_two_known_old_versions(tmp_path):
    cfg = config(tmp_path)
    cutover.validate_manifest(manifest(cfg))
    for version in (cutover.GRAPH_VERSION, "future-unknown"):
        bad = manifest(cfg, threads=[{"id": "t1", "user_id": "u1", "graph_version": version}])
        with pytest.raises(cutover.UnsafeCutover, match="graph version"):
            cutover.validate_manifest(bad)


def test_manifest_rejects_note_path_and_scope_tampering(tmp_path):
    cfg = config(tmp_path)
    with pytest.raises(cutover.UnsafeCutover, match="Unknown memory"):
        cutover.validate_manifest(manifest(cfg, memory_documents=[{"id": "d1", "path": "/etc/passwd"}]))
    with pytest.raises(cutover.UnsafeCutover, match="project and path"):
        cutover.validate_manifest(manifest(cfg, memory_documents=[{"id": "d1", "project_id": "p2",
            "path": "/memories/projects/p1/achievement.md"}]))
    bad = manifest(cfg)
    bad["runs"][0]["status"] = "running"
    with pytest.raises(cutover.UnsafeCutover, match="digest"):
        cutover.validate_manifest(bad)


def test_artifact_paths_reject_escape_directory_and_symlink(tmp_path):
    cfg = config(tmp_path)
    root = Path(cfg.artifact_dir)
    root.mkdir()
    inside = root / "report.json"
    inside.write_text("report")
    assert cutover.artifact_path(inside, config=cfg) == inside.resolve()
    for path in (tmp_path / "paper.pdf", root, root / ".." / "paper.pdf"):
        with pytest.raises(cutover.UnsafeCutover):
            cutover.artifact_path(path, config=cfg)
    try:
        (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("Host does not allow symlink creation; symlink containment check not executed")
    with pytest.raises(cutover.UnsafeCutover):
        cutover.artifact_path(root / "escape" / "paper.pdf", config=cfg)


def test_progress_cannot_overwrite_proof_manifest_or_artifacts(tmp_path):
    cfg = config(tmp_path)
    for path in (tmp_path / "manifest.json", tmp_path / "proof.json", Path(cfg.artifact_dir) / "report.json"):
        with pytest.raises(cutover.UnsafeCutover, match="Progress"):
            cutover.validate_progress_path(path, manifest_path=tmp_path / "manifest.json",
                proof_path=tmp_path / "proof.json", config=cfg)


@pytest.mark.asyncio
async def test_note_and_overview_virtual_files_cleared_global_profile_preserved(tmp_path):
    cfg = config(tmp_path)
    store = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(value={})), adelete=AsyncMock())
    orphan = {"id": "orphan", "user_id": "u2", "key": "/projects/p2/achievement.md", "value_sha256": "hash"}
    assert await cutover.clear_notes_store(store, manifest(cfg, store_files=[orphan])) == 5
    deleted = [call.args for call in store.adelete.call_args_list]
    assert (("u1", "memory", "files"), "/achievement.md") in deleted
    assert (("u2", "memory", "files"), "/projects/p2/achievement.md") in deleted
    assert not any("global" in namespace for namespace, key in deleted)


@pytest.mark.asyncio
async def test_store_snapshot_covers_orphan_work_notes_and_excludes_other_files(monkeypatch):
    monkeypatch.setattr(cutover, "_all", AsyncMock(return_value=[SimpleNamespace(id="u1")]))
    ns = ("u1", "memory", "files")
    store = SimpleNamespace(asearch=AsyncMock(return_value=[
        SimpleNamespace(namespace=ns, key="/projects/p1/achievement.md", value={"content": "PRIVATE NOTE"}),
        SimpleNamespace(namespace=ns, key="/profile.md", value={"content": "PROFILE"}),
    ]))
    snapshot = await cutover.store_note_snapshot(object(), store)
    assert len(snapshot) == 1
    assert "PRIVATE NOTE" not in cutover.previous._canonical(snapshot)
    assert snapshot[0]["key"] == "/projects/p1/achievement.md"


def fake_resources():
    return SimpleNamespace(backend="postgres", store=SimpleNamespace(
        aget=AsyncMock(return_value=None), asearch=AsyncMock(return_value=[]), adelete=AsyncMock()),
        checkpointer=SimpleNamespace(aget_tuple=AsyncMock(return_value=None), adelete_thread=AsyncMock()))


@pytest.mark.asyncio
async def test_redis_unavailable_stops_before_any_checkpoint_file_or_sql_deletion(tmp_path, monkeypatch):
    cfg, resources = config(tmp_path), fake_resources()
    monkeypatch.setattr(cutover, "observed_identity", AsyncMock(return_value="observed"))
    monkeypatch.setattr(cutover, "assert_fixed_scope", AsyncMock())
    client = SimpleNamespace(ping=AsyncMock(side_effect=ConnectionError("unavailable")))
    session = SimpleNamespace(execute=AsyncMock(), flush=AsyncMock())
    with pytest.raises(ConnectionError):
        await cutover.apply_manifest(session, resources, client, manifest(cfg), proof(), config=cfg)
    resources.checkpointer.adelete_thread.assert_not_called()
    assert len(session.execute.call_args_list) == 1  # Advisory lock only.


@pytest.mark.asyncio
async def test_apply_is_bounded_preserves_workspace_and_reports_external_progress(tmp_path, monkeypatch):
    cfg, resources = config(tmp_path), fake_resources()
    root = Path(cfg.artifact_dir)
    root.mkdir()
    artifact = root / "old.json"
    artifact.write_text("old report")
    entry = {"id": "a1", "thread_id": "t1", "run_id": "r1", "user_id": "u1",
        "path": str(artifact), "file_sha256": cutover.artifact_digest(artifact)}
    fixed = manifest(cfg, artifacts=[entry])
    monkeypatch.setattr(cutover, "observed_identity", AsyncMock(return_value="observed"))
    monkeypatch.setattr(cutover, "assert_fixed_scope", AsyncMock())
    monkeypatch.setattr(cutover, "_all", AsyncMock(return_value=[]))
    client = SimpleNamespace(ping=AsyncMock(), xrange=AsyncMock(return_value=[]), xinfo_groups=AsyncMock(return_value=[]))
    session = SimpleNamespace(execute=AsyncMock(), flush=AsyncMock())
    progress = []
    report = await cutover.apply_manifest(session, resources, client, fixed, proof(), config=cfg,
        progress=lambda value: progress.append(dict(value["stages"])))
    assert not artifact.exists()
    assert report["sql_committed"] is False
    assert report["stages"]["artifact_files"] == 1
    assert progress[0] == {"checkpoint_threads": 3}
    statements = [str(c.args[0].compile(dialect=postgresql.dialect())) for c in session.execute.call_args_list]
    assert any("DELETE FROM app.memory_revisions" in s for s in statements)
    assert any("DELETE FROM app.memory_documents" in s for s in statements)
    assert not any(f"DELETE FROM app.{table} " in s for s in statements for table in
        ("workspace_versions", "workspace_candidates", "workspace_projects", "papers", "users"))
    # Reapplying the same fixed scope tolerates the already absent artifact.
    again = await cutover.apply_manifest(session, resources, client, fixed, proof(), config=cfg)
    assert again["stages"]["artifact_files"] == 0


@pytest.mark.asyncio
async def test_store_failure_records_checkpoint_stage_and_never_commits_sql(tmp_path, monkeypatch):
    cfg, resources = config(tmp_path), fake_resources()
    monkeypatch.setattr(cutover, "observed_identity", AsyncMock(return_value="observed"))
    monkeypatch.setattr(cutover, "assert_fixed_scope", AsyncMock())
    monkeypatch.setattr(cutover, "_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(cutover.previous, "clear_scoped_store", AsyncMock(side_effect=ConnectionError()))
    client = SimpleNamespace(ping=AsyncMock(), xrange=AsyncMock(return_value=[]), xinfo_groups=AsyncMock(return_value=[]))
    session = SimpleNamespace(execute=AsyncMock(), flush=AsyncMock())
    progress = []
    with pytest.raises(ConnectionError):
        await cutover.apply_manifest(session, resources, client, manifest(cfg), proof(), config=cfg,
            progress=lambda value: progress.append(dict(value["stages"])))
    assert progress == [{"checkpoint_threads": 3}]
    session.flush.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("status", ["started", "unknown", "running", "pending"])
async def test_uncertain_journal_prevents_manifest_even_if_sandbox_registry_is_empty(sandbox, status):
    run = {"id": "r1", "user_id": "u1"}
    ns = ("sandbox", "operations", "u1", "r1") if sandbox else ("u1", "tool-execution", "r1")
    store = SimpleNamespace(asearch=AsyncMock(return_value=[SimpleNamespace(namespace=ns,
        key="shell", value={"status": status})]))
    with pytest.raises(cutover.UnsafeCutover, match="side effect"):
        await cutover.tool_journal_snapshot(store, [run], sandbox=sandbox)


@pytest.mark.asyncio
async def test_fixed_journal_cleanup_preserves_other_runs_and_global_profiles(tmp_path):
    cfg = config(tmp_path)
    store = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(value={})), adelete=AsyncMock())
    journal = {"id": "journal", "run_id": "r1", "user_id": "u1", "key": "call", "value_sha256": "hash"}
    fixed = manifest(cfg, tool_journals=[journal], sandbox_journals=[journal])
    assert await cutover.clear_tool_journals(store, fixed) == 1
    assert await cutover.clear_tool_journals(store, fixed, sandbox=True) == 1
    assert [c.args for c in store.adelete.call_args_list] == [
        (("u1", "tool-execution", "r1"), "call"), (("sandbox", "operations", "u1", "r1"), "call")]


@pytest.mark.asyncio
async def test_compile_counter_cleanup_is_bound_to_exact_project_and_old_run(tmp_path):
    fixed = manifest(config(tmp_path), compile_counters=[{"id": "r1", "run_id": "r1",
        "user_id": "u1", "project_id": "p1", "value_sha256": "hash"}])
    cutover.validate_manifest(fixed)
    store = SimpleNamespace(adelete=AsyncMock())
    assert await cutover.clear_compile_counters(store, fixed) == 1
    store.adelete.assert_awaited_once_with(("u1", "workspace", "p1", "compile_attempts"), "r1")


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["unknown-version", None])
async def test_any_unknown_graph_version_closes_manifest_selection(tmp_path, monkeypatch, version):
    monkeypatch.setattr(cutover, "_all", AsyncMock(return_value=[SimpleNamespace(graph_version=version)]))
    with pytest.raises(cutover.UnsafeCutover, match="Unknown graph version"):
        await cutover._snapshot(object(), object(), config=config(tmp_path))


@pytest.mark.asyncio
async def test_modified_or_new_fixed_memory_scope_prevents_external_deletion(tmp_path, monkeypatch):
    fixed = manifest(config(tmp_path))
    current = {key: fixed[key] for key in ("threads", "runs", "memory_documents", "memory_revisions",
        "memory_jobs", "artifacts", "store_files", "tool_journals", "sandbox_journals", "compile_counters")}
    current["memory_documents"] = [{**fixed["memory_documents"][0], "revision": 2}]
    monkeypatch.setattr(cutover, "_snapshot", AsyncMock(return_value=current))
    with pytest.raises(cutover.UnsafeCutover, match="memory_documents.*scope changed"):
        await cutover.assert_fixed_scope(object(), object(), fixed, config=config(tmp_path))
