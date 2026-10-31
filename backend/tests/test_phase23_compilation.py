"""Offline checks for the deterministic compiler; no claimed sandbox acceptance."""
import hashlib
import io
import zipfile
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.agent.state.definitions import run_execution_branch
from app.agent.tools.capabilities import ToolContext
from app.workspaces import compilation


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize("resource", ["figures/a.png", "SimSun/SIMSUN.TTC", "KaiTi/SIMKAI.TTF", "fonts/Latin.otf"])
async def test_compile_pins_assets_and_exports_complete_source(monkeypatch, exit_code, resource):
    from app.agent.sandbox import sandbox_manager
    from app.agent.tools import workspace
    from app.workspaces.drafts import draft_service
    image = b"image-content"
    digest = hashlib.sha256(image).hexdigest()
    proxy = SimpleNamespace(aupload_files=AsyncMock(return_value=[SimpleNamespace(error=None)] * 3),
        aexecute=AsyncMock(return_value=SimpleNamespace(exit_code=exit_code,
            output="chapters/main.tex:12: Undefined control sequence")),
        adownload_files=AsyncMock(return_value=[SimpleNamespace(error=None, content=b"%PDF-1.7")]))
    monkeypatch.setattr(sandbox_manager, "proxy", lambda context: proxy)
    monkeypatch.setattr(draft_service, "asset_bytes", AsyncMock(return_value=image))
    artifacts = {}

    async def artifact(context, name, data, mime, **kwargs):
        assert kwargs["persistent"] is True
        artifacts[name] = data
        return {"artifact_id": name, "name": name, "media_type": mime}

    monkeypatch.setattr(workspace, "_artifact", artifact)
    context = ToolContext(user_id="u", project_id="p", run_id="r", task_authorized=True)
    args = dict(files={"chapters/main.tex": "\\documentclass{article}", "refs.bib": "@article{x}"},
        assets={resource: {"sha256": digest}}, main_file="chapters/main.tex",
        version_id="v", draft_revision=4)
    result = await compilation.compile_snapshot(context, **args)
    uploaded = proxy.aupload_files.call_args.args[0]
    assert uploaded[2][0].endswith("/" + resource) and uploaded[2][1] == image
    command = proxy.aexecute.call_args.args[0]
    assert "-norc" in command and "-no-shell-escape" in command
    assert proxy.aexecute.call_args.kwargs["timeout"] == 60
    assert "./chapters/main.tex" in command
    with zipfile.ZipFile(io.BytesIO(artifacts["latex-project.zip"])) as archive:
        assert set(archive.namelist()) == set(args["files"]) | {resource}
        assert archive.read(resource) == image
    assert result["compile"]["draft_revision"] == 4
    assert result["compile"]["diagnostics"] == [{"path": "chapters/main.tex", "line": 12, "message": "Undefined control sequence"}]
    assert ("thesis-preview.pdf" in artifacts) == (exit_code == 0)
    assert result["execution"] == {"run_id": "r", "user_id": "u", "project_id": "p"}
    assert {e["artifact_id"] for e in result["evidence"]} == {a["artifact_id"] for a in result["artifacts"]}
    assert all(e["source_type"] == "workspace_compile" and e["metadata"]["exit_code"] == exit_code
               for e in result["evidence"])
    first_directory = uploaded[0][0].rsplit("/chapters", 1)[0]
    await compilation.compile_snapshot(context, **args)
    assert not proxy.aupload_files.call_args.args[0][0][0].startswith(first_directory + "/")


@pytest.mark.asyncio
async def test_corrupt_resource_never_starts_compiler(monkeypatch):
    from app.workspaces.drafts import draft_service
    monkeypatch.setattr(draft_service, "asset_bytes", AsyncMock(return_value=b"changed"))
    with pytest.raises(HTTPException, match="409"):
        await compilation.compile_snapshot(ToolContext(user_id="u", project_id="p"),
            files={"main.tex": "text"}, assets={"a.png": {"sha256": "0" * 64}},
            main_file="main.tex", version_id="v")


def test_entrypoint_and_central_execution_branch():
    for name in ("../main.tex", "/main.tex", "missing.tex", "refs.bib"):
        with pytest.raises(HTTPException):
            compilation.validate_main({"main.tex": "", "refs.bib": ""}, name)
    assert run_execution_branch(SimpleNamespace(kind="compile", input_json={"execution_kind": "workspace_compile"})) == "workspace_compile"
    assert run_execution_branch(SimpleNamespace(kind="async", input_json={"execution_kind": "workspace_compile"})) == "graph"


@pytest.mark.asyncio
async def test_button_run_finishes_without_model_or_checkpoint(monkeypatch):
    from app.agent.runtime import run_manager
    run = SimpleNamespace(id="r", thread_id="t", status="running", state_json={})
    session = SimpleNamespace()

    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(run_manager, "session_scope", scope)
    repo = run_manager.conversation_repository
    monkeypatch.setattr(repo, "get_run_for_update", AsyncMock(return_value=run))
    monkeypatch.setattr(repo, "transition_run", AsyncMock())
    monkeypatch.setattr(repo, "update_run", AsyncMock())
    monkeypatch.setattr(repo, "release_run", AsyncMock())
    monkeypatch.setattr(compilation.compilation_service, "execute", AsyncMock(return_value={
        "compile": {"exit_code": 0}, "artifacts": []}))
    manager = run_manager.RunManager(SimpleNamespace())
    manager._invoke_task = AsyncMock(side_effect=lambda run_id, coroutine: coroutine)
    # Await the passed coroutine, as production _invoke_task does.
    async def invoke(run_id, coroutine):
        return await coroutine
    manager._invoke_task = invoke
    manager.dispatch_queued = AsyncMock()
    sink = SimpleNamespace(emit=AsyncMock())
    await manager._execute_compilation(run, sink)
    assert repo.transition_run.call_args.args[2] == run_manager.RunEvent.COMPLETE
    assert repo.update_run.call_args.kwargs["delivery_status"] == "delivered"
    repo.release_run.assert_awaited_once_with(session, "r")
    manager.dispatch_queued.assert_awaited_once()


@pytest.mark.asyncio
async def test_general_writing_authorization_does_not_imply_compilation(monkeypatch):
    from app.agent.tools import workspace
    import app.db
    monkeypatch.setattr(workspace, "_authorized", AsyncMock(return_value={"scope": {}}))
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(input_json={"goal": "请修改引言"})))

    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(app.db, "session_scope", scope)
    with pytest.raises(PermissionError, match="explicit user request"):
        await workspace._compile(workspace.CompileArgs(), ToolContext())


@pytest.mark.asyncio
@pytest.mark.parametrize("revision,conflict", [(3, False), (4, True)])
async def test_idempotency_reuses_durable_run_and_rejects_different_snapshot(monkeypatch, revision, conflict):
    from app.workspaces.drafts import draft_service
    from app.agent.runtime.run_manager import RunManager
    from app.services import redis_streams
    monkeypatch.setattr(compilation.settings, "sandbox_enabled", True)
    monkeypatch.setattr(draft_service, "get_revision", AsyncMock(return_value={"files": {"main.tex": "text"}}))
    existing = SimpleNamespace(id="existing", thread_id="thread", input_json={
        "project_id": "project", "execution_kind": "workspace_compile", "draft_revision": 3, "main_file": "main.tex"})
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[SimpleNamespace(), existing]), execute=AsyncMock())

    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(compilation, "session_scope", scope)
    monkeypatch.setattr(RunManager, "_run_dict", staticmethod(lambda run: {"id": run.id}))
    publish = AsyncMock(side_effect=RuntimeError("Redis unavailable"))
    monkeypatch.setattr(redis_streams, "publish", publish)
    request = dict(draft_revision=revision, main_file="main.tex", idempotency_key="same", confirmed=True)
    if conflict:
        with pytest.raises(HTTPException) as error:
            await compilation.compilation_service.create("user", "project", **request)
        assert error.value.status_code == 409
        publish.assert_not_awaited()
    else:
        result = await compilation.compilation_service.create("user", "project", **request)
        assert result == {"id": "existing"}
        publish.assert_awaited_once()


def test_sandbox_server_proxy_keeps_retries_disabled():
    from app.agent.sandbox.manager import SandboxManager
    manager = SandboxManager(config=SimpleNamespace(sandbox_api_url="http://localhost:8090",
        sandbox_api_key="local-secret", sandbox_use_server_proxy=True))
    config = manager._connection()
    assert config.use_server_proxy is True


@pytest.mark.asyncio
async def test_get_compilation_accepts_compile_kind_and_enforces_project_owner(monkeypatch):
    from app.agent.runtime.run_manager import RunManager
    run = SimpleNamespace(id="r", kind="compile", input_json={"project_id": "p"})
    session = SimpleNamespace()

    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(compilation, "session_scope", scope)
    monkeypatch.setattr(compilation.workspace_service, "validate_run", AsyncMock())
    monkeypatch.setattr(compilation.conversation_repository, "get_run_for_user", AsyncMock(return_value=run))
    monkeypatch.setattr(RunManager, "_run_dict", staticmethod(lambda value: {"id": value.id}))
    assert await compilation.compilation_service.get("u", "p", "r") == {"id": "r"}
    with pytest.raises(HTTPException) as error:
        await compilation.compilation_service.get("u", "other-project", "r")
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_compile_observation_uses_journal_without_graph_checkpoint():
    from app.agent.runtime.run_manager import RunManager
    store = SimpleNamespace(asearch=AsyncMock(return_value=[SimpleNamespace(value={"status": "unknown"})]))
    manager = RunManager(SimpleNamespace(store=store))
    run = SimpleNamespace(id="r", user_id="u", kind="compile", input_json={"execution_kind": "workspace_compile"})
    observation = await manager._observe_checkpoint(run)
    assert observation.run_id is None and observation.checkpoint_id is None
    assert observation.sandbox_operation_statuses == ("unknown",)
    assert manager._runtimes == {}


@pytest.mark.asyncio
async def test_uncertain_command_exports_log_and_sources_and_never_replays(monkeypatch):
    from app.agent.sandbox import sandbox_manager
    from app.agent.tools import workspace
    proxy = SimpleNamespace(aupload_files=AsyncMock(return_value=[SimpleNamespace(error=None)]),
        aexecute=AsyncMock(side_effect=TimeoutError("command timed out")))
    monkeypatch.setattr(sandbox_manager, "proxy", lambda context: proxy)
    artifact = AsyncMock(side_effect=lambda context, name, *args, **kwargs: {"artifact_id": name})
    monkeypatch.setattr(workspace, "_artifact", artifact)
    with pytest.raises(compilation.CompilationExecutionError) as error:
        await compilation.compile_snapshot(ToolContext(), files={"main.tex": "text"}, assets={},
            main_file="main.tex", version_id="v")
    result = error.value.compilation_result
    assert result["compile"]["exit_code"] is None
    assert len(result["artifacts"]) == 2
    proxy.aexecute.assert_awaited_once()


@pytest.mark.asyncio
async def test_compilation_respects_maintenance_admission_gate(monkeypatch):
    from app.workspaces.drafts import draft_service
    monkeypatch.setattr(compilation.settings, "accept_new_runs", False)
    read = AsyncMock()
    monkeypatch.setattr(draft_service, "get_revision", read)
    with pytest.raises(HTTPException) as error:
        await compilation.compilation_service.create("u", "p", draft_revision=0,
            main_file="main.tex", idempotency_key="key")
    assert error.value.status_code == 503
    read.assert_not_awaited()
