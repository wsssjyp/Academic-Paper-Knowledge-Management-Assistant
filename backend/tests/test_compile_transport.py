"""Resource staging and ambiguous outcomes must not lose diagnostics or replay."""
import asyncio
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import zipfile
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from app.agent.governance import Governance
from app.agent.tools.capabilities import ToolContext, ToolSpec
from app.workspaces import compilation


@pytest.mark.asyncio
@pytest.mark.parametrize("staging_ok", [True, False])
async def test_persistent_compilation_reuses_verified_assets_and_keeps_logs(monkeypatch, staging_ok):
    from app.agent.sandbox import sandbox_manager
    from app.agent.tools import workspace
    from app.workspaces.drafts import draft_service

    monkeypatch.setattr(compilation.settings, "sandbox_user_enabled", True)
    data = b"pinned-font"
    assets = {"fonts/font.ttf": {"sha256": hashlib.sha256(data).hexdigest()}}
    proxy = SimpleNamespace(aupload_files=AsyncMock(return_value=[SimpleNamespace(error=None)]),
        aexecute=AsyncMock(side_effect=[SimpleNamespace(exit_code=0 if staging_ok else 1, output="asset hash mismatch"),
            SimpleNamespace(exit_code=0, output="compiled")]),
        adownload_files=AsyncMock(return_value=[SimpleNamespace(error=None, content=b"%PDF")]))
    monkeypatch.setattr(sandbox_manager, "proxy", lambda context: proxy)
    monkeypatch.setattr(draft_service, "asset_bytes", AsyncMock(return_value=data))
    artifacts = {}
    async def artifact(context, name, content, *args, **kwargs):
        artifacts[name] = content
        return {"artifact_id": name}
    monkeypatch.setattr(workspace, "_artifact", artifact)
    result = await compilation.compile_snapshot(ToolContext(user_id="u", project_id="p", run_id="r"),
        files={"template.tex": "body"}, assets=assets, main_file="template.tex", version_id="v")
    assert len(proxy.aupload_files.await_args.args[0]) == 1
    assert proxy.aupload_files.await_args.args[0][0][0].endswith("template.tex")
    assert proxy.aexecute.await_count == (2 if staging_ok else 1)
    assert "latexmk" not in proxy.aexecute.await_args_list[0].args[0]
    assert result["compile"]["phase"] == ("compiler" if staging_ok else "staging")
    assert ("thesis-preview.pdf" in artifacts) == staging_ok
    assert "compile-log.json" in artifacts
    with zipfile.ZipFile(io.BytesIO(artifacts["latex-project.zip"])) as archive:
        assert archive.read("fonts/font.ttf") == data


def test_asset_copy_script_checks_actual_mount_bytes_and_quotes_paths(tmp_path):
    source, destination = tmp_path / "formal", tmp_path / "candidate"
    source.mkdir()
    name = "font's name.ttf"
    (source / name).write_bytes(b"pinned")
    assets = {name: {"sha256": hashlib.sha256(b"pinned").hexdigest()}}
    command = shlex.split(compilation.asset_staging_command(str(destination), assets))
    command[0] = sys.executable
    environment = {**os.environ, "FORMAL": str(source)}
    result = subprocess.run(command, env=environment, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (destination / name).read_bytes() == b"pinned"
    (source / name).write_bytes(b"changed")
    result = subprocess.run(command, env=environment, capture_output=True, text=True)
    assert result.returncode != 0 and "hash mismatch" in result.stderr
    assert (destination / name).read_bytes() == b"pinned"


class EmptyArgs(BaseModel):
    pass


@pytest.mark.asyncio
async def test_tool_timeout_has_a_useful_nonempty_error():
    async def hang(args, context):
        await asyncio.Event().wait()
    receipt = await Governance().execute(ToolSpec(name="workspace_compile", description="compile", args_schema=EmptyArgs,
        handler=hang, timeout_seconds=0.01, retryable=False), {}, ToolContext())
    assert receipt.status == "error" and "timed out" in receipt.error
    assert "do not automatically replay" in receipt.error


@pytest.mark.asyncio
async def test_staging_timeout_keeps_log_bundle_and_phase_in_tool_receipt(monkeypatch):
    from app.agent.sandbox import sandbox_manager
    from app.agent.tools import workspace
    proxy = SimpleNamespace(aupload_files=AsyncMock(side_effect=TimeoutError()), aexecute=AsyncMock())
    monkeypatch.setattr(sandbox_manager, "proxy", lambda context: proxy)
    monkeypatch.setattr(workspace, "_artifact", AsyncMock(side_effect=lambda context, name, *a, **k: {"artifact_id": name}))
    async def compile_task(args, context):
        return await compilation.compile_snapshot(context, files={"template.tex": "body"}, assets={},
            main_file="template.tex", version_id="v")
    receipt = await Governance().execute(ToolSpec(name="workspace_compile", description="compile", args_schema=EmptyArgs,
        handler=compile_task, retryable=False), {}, ToolContext(user_id="u", project_id="p", run_id="r"))
    assert receipt.status == "error" and "staging" in receipt.error
    assert receipt.output["compile"]["phase"] == "staging"
    assert {a["artifact_id"] for a in receipt.output["artifacts"]} == {"compile-log.json", "latex-project.zip"}
    proxy.aexecute.assert_not_awaited()


@pytest.mark.asyncio
async def test_final_answer_with_unknown_sandbox_operation_interrupts_instead_of_completing(monkeypatch):
    from app.agent.runtime import run_manager
    from app.agent.state.definitions import RunEvent
    run = SimpleNamespace(id="r", thread_id="t", status="running", kind="async",
        input_json={"task_type": "compile"}, state_json={})
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr(run_manager, "session_scope", scope)
    repo = run_manager.conversation_repository
    monkeypatch.setattr(repo, "get_run_for_update", AsyncMock(return_value=run))
    transition, update, release = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(repo, "transition_run", transition)
    monkeypatch.setattr(repo, "update_run", update)
    monkeypatch.setattr(repo, "release_run", release)
    manager = run_manager.RunManager(SimpleNamespace())
    monkeypatch.setattr(manager, "_observe_checkpoint", AsyncMock(return_value=SimpleNamespace(sandbox_operation_statuses=("unknown",))))
    await manager._complete("r", "t", {"final_answer": {"summary": "编译结果未知"}})
    assert transition.await_args.args[2] == RunEvent.INTERRUPT
    assert "reconciliation" in update.await_args.kwargs["error"]
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_recovery_checks_unknown_upload_before_final_answer(monkeypatch):
    from app.agent.runtime import run_manager
    from app.agent.state.definitions import GRAPH_VERSION, RunEvent
    from app.models.orm import utcnow

    run = SimpleNamespace(id="r", thread_id="t", user_id="u", status="running", kind="async",
        input_json={"task_type": "compile"}, state_json={}, updated_at=utcnow() - timedelta(minutes=1))
    snapshot = SimpleNamespace(values={"control": {"run_id": "r"}, "final_answer": {"summary": "unknown"}},
        interrupts=(), next=(), config={"configurable": {"checkpoint_id": "c"}})
    runtime = SimpleNamespace(store=SimpleNamespace(asearch=AsyncMock(return_value=[SimpleNamespace(value={"status": "unknown"})])),
        _config=lambda thread: {}, _check_checkpoint_version=AsyncMock(), graph=SimpleNamespace(aget_state=AsyncMock(return_value=snapshot)))
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [run]))
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(execute=AsyncMock(return_value=result))
    @asynccontextmanager
    async def lock(*args):
        yield True
    monkeypatch.setattr(run_manager, "session_scope", scope)
    repo = run_manager.conversation_repository
    monkeypatch.setattr(repo, "get_run", AsyncMock(return_value=run))
    monkeypatch.setattr(repo, "get_thread", AsyncMock(return_value=SimpleNamespace(graph_version=GRAPH_VERSION, active_run_id="r")))
    transition, release = AsyncMock(), AsyncMock()
    monkeypatch.setattr(repo, "transition_run", transition)
    monkeypatch.setattr(repo, "release_run", release)
    monkeypatch.setattr(repo, "update_run", AsyncMock())
    manager = run_manager.RunManager(runtime)
    monkeypatch.setattr(manager, "_execution_lock", lock)
    monkeypatch.setattr(manager, "_runtime_for", lambda rid: runtime)
    complete = AsyncMock()
    monkeypatch.setattr(manager, "_complete", complete)
    await manager.reconcile_stale_runs()
    complete.assert_not_awaited()
    assert transition.await_args.args[2] == RunEvent.INTERRUPT
    release.assert_awaited_once()
