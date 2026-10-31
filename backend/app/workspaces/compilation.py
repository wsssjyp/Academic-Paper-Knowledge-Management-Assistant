"""Pinned LaTeX compilation shared by explicit tools and deterministic Runs."""
from __future__ import annotations

import hashlib
import asyncio
import io
import json
import re
import shlex
import time
import zipfile
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, or_, func

from app.config import settings
from app.db import session_scope
from app.models.orm import Artifact, Event, Run, Thread, utcnow
from app.repositories.conversation import conversation_repository
from app.workspaces.service import safe_path, workspace_service, transaction_lock


class CompilationExecutionError(RuntimeError):
    """An uncertain command is never replayed, but its diagnostics remain available."""
    def __init__(self, message, result):
        super().__init__(message)
        self.compilation_result = result


def validate_main(files: dict, main_file: str) -> str:
    path = safe_path(main_file)
    if not path.endswith(".tex") or path not in files:
        raise HTTPException(422, "LaTeX entry must identify a text .tex file in the selected revision")
    return path


def log_diagnostics(output: str) -> list[dict]:
    """XeLaTeX's file-line-error output, without guessing file names."""
    return [{"path": match[1], "line": int(match[2]), "message": match[3]}
            for line in output.splitlines()
            if (match := re.match(r"^(?:\./)?([^:\r\n]+\.(?:tex|sty|cls|bib)):(\d+):\s*(.*)$", line))]


def asset_staging_command(directory: str, assets: dict) -> str:
    """Copy verified assets from the task's immutable mount inside the sandbox.

    Large fonts already exist in the pinned formal view. Sending them again as
    hundreds of 32 KiB remote commands can exhaust the tool deadline.
    """
    script = (
        "import hashlib,json,os,sys; from pathlib import Path\n"
        "source=Path(os.environ['FORMAL']); destination=Path(sys.argv[1])\n"
        "for name, expected in json.loads(sys.argv[2]).items():\n"
        " data=(source/name).read_bytes()\n"
        " if hashlib.sha256(data).hexdigest()!=expected['sha256']: raise ValueError('Pinned asset hash mismatch: '+name)\n"
        " target=destination/name; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(data)\n"
    )
    manifest = {safe_path(name): {"sha256": entry["sha256"]} for name, entry in assets.items()}
    return shlex.join(["/usr/bin/python3", "-c", script, directory, json.dumps(manifest)])


async def compile_snapshot(context, *, files: dict[str, str], assets: dict,
                           main_file: str, version_id: str, draft_revision: int | None = None,
                           candidate_id: str | None = None, missing_facts=None) -> dict:
    from app.agent.sandbox import sandbox_manager
    from app.agent.tools.workspace import _artifact
    from app.workspaces.drafts import draft_service

    main_file = validate_main(files, main_file)
    payload = {safe_path(name): content.encode("utf-8") for name, content in files.items()}
    for name, asset in assets.items():
        name = safe_path(name)
        if name in payload:
            raise HTTPException(422, "Text and resource paths overlap")
        content = await draft_service.asset_bytes(context.user_id, context.project_id, asset["sha256"])
        if hashlib.sha256(content).hexdigest() != asset["sha256"]:
            raise HTTPException(409, "Compilation resource integrity failure")
        payload[name] = content
    # Every attempt gets a fresh tree, including retries within the same Run.
    directory = f"/workspace/candidate/compilation-{uuid4().hex}"
    if settings.sandbox_user_enabled:
        # The persistent user container resolves each task's actual cwd. File
        # tools and the shell both interpret this as a task-relative directory.
        directory = directory.removeprefix("/workspace/candidate/")
    proxy = sandbox_manager.proxy(context)
    # -norc prevents imported latexmkrc execution. A fixed jobname gives nested
    # main files a stable output location. Never enable package downloads.
    command = (f"cd {shlex.quote(directory)} && latexmk -norc -xelatex "
               "-interaction=nonstopmode -halt-on-error -file-line-error "
               "-latexoption=-no-shell-escape -jobname=thesis-preview " + shlex.quote("./" + main_file))
    execution_error = None
    phase = "staging"
    try:
        async with asyncio.timeout(150):
            reuse_assets = settings.sandbox_user_enabled and bool(assets)
            transfers = {name: data for name, data in payload.items() if not reuse_assets or name not in assets}
            uploads = await proxy.aupload_files([(f"{directory}/{name}", data) for name, data in transfers.items()])
            if len(uploads) != len(transfers) or any(item.error for item in uploads):
                raise RuntimeError("Could not stage the pinned LaTeX revision")
            staged = await proxy.aexecute(asset_staging_command(directory, assets), timeout=60) if reuse_assets else None
            if staged is not None and staged.exit_code != 0:
                exit_code, output = staged.exit_code, "Pinned resource staging failed:\n" + staged.output
            else:
                phase = "compiler"
                result = await proxy.aexecute(command, timeout=60)
                exit_code, output = result.exit_code, result.output
    except Exception as exc:
        execution_error = exc
        exit_code, output = None, (f"Compilation result is unknown during {phase} ({type(exc).__name__}: "
            f"{str(exc) or ('deadline exceeded' if isinstance(exc, TimeoutError) else 'no exception message')}); "
            "reconcile before a new explicit attempt.")
    missing = list(dict.fromkeys(missing_facts or []))
    diagnostics = {"version_id": version_id, "draft_revision": draft_revision,
                   "candidate_id": candidate_id, "main_file": main_file,
                   "phase": phase,
                   "exit_code": exit_code, "output": output,
                   "diagnostics": log_diagnostics(output), "missing_facts": missing}
    artifacts = [await _artifact(context, "compile-log.json",
        json.dumps(diagnostics, ensure_ascii=False).encode(), "application/json",
        kind="compile_log", version_id=version_id, missing_facts=missing, persistent=True)]
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in payload.items():
            archive.writestr(name, data)
    artifacts.append(await _artifact(context, "latex-project.zip", bundle.getvalue(),
        "application/zip", kind="compile_source", version_id=version_id, missing_facts=missing, persistent=True))
    if exit_code == 0:
        downloaded = (await proxy.adownload_files([f"{directory}/thesis-preview.pdf"]))[0]
        if downloaded.error or downloaded.content is None:
            raise RuntimeError("Compilation completed but the PDF could not be retrieved")
        artifacts.append(await _artifact(context, "thesis-preview.pdf", downloaded.content,
            "application/pdf", kind="workspace_pdf", version_id=version_id, missing_facts=missing, persistent=True))
    for artifact in artifacts:
        artifact["draft_revision"] = draft_revision
    receipt = {"summary": "PDF 已生成。" if exit_code == 0 else "编译失败，请查看日志。",
               "compile": diagnostics, "artifacts": artifacts, "missing_facts": missing}
    from app.workspaces.compilation_evidence import compilation_evidence
    receipt["execution"] = {"run_id": context.run_id, "user_id": context.user_id,
                            "project_id": context.project_id}
    receipt["evidence"] = compilation_evidence(receipt)
    if execution_error is not None:
        raise CompilationExecutionError(output, receipt) from execution_error
    return receipt


class CompilationService:
    @staticmethod
    def _tool_query(user_id, project_id):
        # Persisted tool receipts remain authoritative even if the parent model's
        # final answer failed validation. Never derive a PDF from model output.
        return (select(Event, Run).join(Run, Event.run_id == Run.id)
            .join(Thread, Run.thread_id == Thread.id).where(
                Run.user_id == user_id, Thread.user_id == user_id,
                Thread.project_id == project_id, Event.type == "tool.finished",
                Event.payload["tool_name"].astext == "workspace_compile",
                Event.payload["output"].has_key("compile"))
            .order_by(Event.created_at.desc(), Event.id.desc()))

    @staticmethod
    def _tool_view(event, run):
        from app.agent.runtime.run_manager import RunManager
        output = event.payload["output"]
        ok = output["compile"].get("exit_code") == 0
        return {**RunManager._run_dict(run), "kind": "agent_compile", "source_kind": "agent",
            "output": output, "status": "completed" if ok else "failed",
            "done": True, "delivered": True, "error": None if ok else "编译未成功，请查看日志。",
            "created_at": event.created_at, "updated_at": event.created_at}

    async def create(self, user_id, project_id, *, draft_revision, main_file, idempotency_key, thread_id=None, confirmed=False):
        from app.workspaces.drafts import draft_service
        from app.agent.runtime.run_manager import RunManager
        from app.models.workspace import WorkspaceProject
        from app.services.redis_streams import publish
        if not settings.accept_new_runs:
            raise HTTPException(503, "New runs are disabled during maintenance")
        if not settings.sandbox_enabled:
            raise HTTPException(503, "Sandbox execution is disabled")
        if confirmed is not True:
            raise HTTPException(403, "Explicit confirmation is required for this compilation")
        snapshot = await draft_service.get_revision(user_id, project_id, draft_revision)
        main_file = validate_main(snapshot["files"], main_file)
        async with session_scope() as session:
            # Match authorization's user -> project lock order. Run admission and
            # its exact grant commit atomically before a worker can see the Run.
            await transaction_lock(session, user_id)
            # Serialize project-wide idempotency and implicit compile-thread creation.
            project = await session.scalar(select(WorkspaceProject).where(
                WorkspaceProject.id == project_id, WorkspaceProject.user_id == user_id).with_for_update())
            if project is None:
                raise HTTPException(404, "Project not found")
            existing = await session.scalar(select(Run).where(Run.user_id == user_id,
                Run.kind == "compile", Run.input_json["project_id"].astext == project_id,
                Run.idempotency_key == f"compile:{idempotency_key}"))
            scope = {"project_id": project_id, "execution_kind": "workspace_compile",
                     "draft_revision": draft_revision, "main_file": main_file}
            if existing is not None:
                if any(existing.input_json.get(key) != value for key, value in scope.items()) or (thread_id and existing.thread_id != thread_id):
                    raise HTTPException(409, "Idempotency key is bound to a different compilation")
                result = RunManager._run_dict(existing)
                run_id = existing.id
            else:
                if thread_id:
                    thread = await conversation_repository.get_thread(session, thread_id, user_id=user_id)
                    if thread is None or thread.project_id != project_id:
                        raise HTTPException(404, "Project conversation not found")
                else:
                    thread = await session.scalar(select(Thread).where(Thread.user_id == user_id,
                        Thread.project_id == project_id,
                        Thread.metadata_json["workspace_compilation"].astext == "true",
                        Thread.archived_at.is_(None)).order_by(Thread.created_at).limit(1))
                    if thread is None:
                        thread = await conversation_repository.create_thread(session, user_id=user_id,
                            project_id=project_id, title="论文编译", metadata={"workspace_compilation": True})
                run = await conversation_repository.create_run(session, user_id=user_id, thread_id=thread.id,
                    goal=f"编译草稿修订 {draft_revision}", kind="compile", input_scope=scope,
                    idempotency_key=f"compile:{idempotency_key}")
                await workspace_service.create_task_authorization(user_id, project_id, run.id,
                    "compile", target_path=main_file, session=session)
                await workspace_service.approve_task(user_id, run.id, True, session=session)
                result, run_id = RunManager._run_dict(run), run.id
        try:
            await publish(settings.agent_run_stream, {"run_id": run_id})
        except Exception:
            pass  # SQL queue is authoritative; dispatch_queued retries publication.
        return result

    async def get(self, user_id, project_id, run_id):
        from app.agent.runtime.run_manager import RunManager
        await workspace_service.validate_run(user_id, project_id)
        async with session_scope() as session:
            run = await conversation_repository.get_run_for_user(session, run_id, user_id)
            if run is None or run.input_json.get("project_id") != project_id:
                raise HTTPException(404, "Compilation not found")
            if run.kind != "compile":
                row = (await session.execute(self._tool_query(user_id, project_id)
                    .where(Run.id == run_id).limit(1))).first()
                if row is None:
                    raise HTTPException(404, "Compilation not found")
                return self._tool_view(*row)
            return RunManager._run_dict(run)

    async def latest(self, user_id, project_id):
        from app.agent.runtime.run_manager import RunManager
        await workspace_service.validate_run(user_id, project_id)
        async with session_scope() as session:
            query = select(Run).where(Run.user_id == user_id, Run.kind == "compile",
                Run.input_json["project_id"].astext == project_id).order_by(Run.created_at.desc())
            latest = await session.scalar(query.limit(1))
            successful = await session.scalar(query.where(Run.status == "completed",
                Run.output_json["compile"]["exit_code"].astext == "0",
                select(Artifact.id).where(Artifact.run_id == Run.id,
                    Artifact.kind == "workspace_pdf",
                    or_(Artifact.expires_at.is_(None), Artifact.expires_at > utcnow())).exists()).limit(1))
            tools = self._tool_query(user_id, project_id)
            tool_latest = (await session.execute(tools.limit(1))).first()
            # Bind the available PDF to this exact attempt, not any PDF in the Run.
            available_pdf = select(Artifact.id).where(Artifact.run_id == Run.id,
                Artifact.user_id == user_id, Artifact.kind == "workspace_pdf",
                or_(Artifact.expires_at.is_(None), Artifact.expires_at > utcnow()),
                Event.payload["output"]["artifacts"].op("@>")(
                    func.jsonb_build_array(func.jsonb_build_object("artifact_id", Artifact.id))))
            tool_successful = (await session.execute(tools.where(
                Event.payload["output"]["compile"]["exit_code"].astext == "0",
                available_pdf.correlate(Run, Event).exists()).limit(1))).first()
            def newest(deterministic, tool):
                values = ([RunManager._run_dict(deterministic)] if deterministic else [])
                if tool:
                    values.append(self._tool_view(*tool))
                return max(values, key=lambda item: item["created_at"]) if values else None
            return {"latest": newest(latest, tool_latest),
                    "last_successful": newest(successful, tool_successful)}

    async def execute(self, run, sink):
        from app.agent.sandbox import sandbox_manager
        from app.agent.tools.capabilities import ToolContext
        from app.workspaces.drafts import draft_service
        snapshot = await draft_service.get_revision(run.user_id, run.input_json["project_id"], run.input_json["draft_revision"])
        context = ToolContext(user_id=run.user_id, project_id=run.input_json["project_id"],
            thread_id=run.thread_id, run_id=run.id, root_run_id=run.id, task_authorized=True)
        manifest = await workspace_service.snapshot(run.user_id, context.project_id, run_id=run.id)
        started = time.monotonic()
        identity = {"action": "compile", "tool_name": "workspace_compile",
            "tool_call_id": f"{run.id}:compile", "draft_revision": snapshot["revision"]}
        await sink.emit("workspace.compile.started", {"action": "compile", "status": "running",
            **identity, "event_key": f"{run.id}:compile:started"})
        try:
            async with sandbox_manager.task(context, manifest, sink=sink.emit):
                result = await compile_snapshot(context, files=snapshot["files"], assets=snapshot.get("assets", {}),
                    main_file=run.input_json["main_file"], version_id=snapshot["base_version_id"],
                    draft_revision=snapshot["revision"])
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
            await sink.emit(f"workspace.compile.{status}", {**identity, "status": status,
                "event_key": f"{run.id}:compile:{status}",
                "duration_ms": round((time.monotonic() - started) * 1000)})
            raise
        status = "completed" if result["compile"]["exit_code"] == 0 else "failed"
        await sink.emit(f"workspace.compile.{status}", {**identity, "status": status,
            "event_key": f"{run.id}:compile:{status}",
            "duration_ms": round((time.monotonic() - started) * 1000)})
        return result


compilation_service = CompilationService()
