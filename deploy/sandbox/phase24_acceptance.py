"""Real Phase 24 SDK/PostgreSQL acceptance. Never targets the application DB.

Run inside the isolated backend container with POSTGRES_URL pointing to an
acceptance database and SANDBOX_STORAGE_ROOT mounted at the same host path.
No mocks are used. --idle-seconds 905 opts into the real 15 minute idle check.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shlex
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from acceptance import png_pixel, require


async def acceptance(report, output, idle_seconds):
    from app.config import settings
    from app.db import session_factory, engine, lease_engine
    from app.agent.resources import AgentResources
    from app.agent.sandbox.persistent import PersistentSandboxManager
    from app.agent.sandbox.manager import _task, SandboxUnavailable
    from app.models.orm import User, Thread, Run
    from app.models.workspace import WorkspaceProject, WorkspaceTaskAuthorization
    from app.models.subtask import AgentSubtask
    from opensandbox.manager import SandboxManager as RemoteManager
    from opensandbox.exceptions import SandboxApiException
    from opensandbox.models.execd import RunCommandOpts

    require(version("opensandbox") == "1.1.1", "requires SDK 1.1.1")
    require("acceptance" in settings.postgres_url, "Refusing a non-acceptance database")
    root = Path(settings.sandbox_storage_root).resolve()
    require(root.is_absolute() and "acceptance" in str(root), "Requires an isolated acceptance storage root")
    config = settings.model_copy(update={"sandbox_enabled": True, "sandbox_user_enabled": True,
        "sandbox_use_server_proxy": True, "sandbox_idle_seconds": 900,
        "sandbox_run_timeout_seconds": 600, "sandbox_command_timeout_seconds": 60,
        "sandbox_max_instances": 2})
    resources = AgentResources()
    manager = PersistentSandboxManager(resources, config)
    contexts, manifests = [], []
    owned_users = []
    artifacts = output.parent / (output.stem + "-" + report["acceptance_id"])
    artifacts.mkdir(parents=True, exist_ok=False)
    report.update(scope="real PostgreSQL authorization, Store, SDK, kernel and Chinese TeX; no mocks",
                  sdk_version=version("opensandbox"), artifacts=str(artifacts))

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def passed(name, **data):
        report["checks"].append({"name": name, "status": "passed", **data})
        print("PASS " + name, flush=True)
        save()

    async def command(proxy, cmd, success=True, timeout=15):
        result = await proxy.aexecute(cmd, timeout=timeout)
        require((result.exit_code == 0) == success, f"Unexpected command result {result.exit_code}: {result.output[-1800:]}")
        return result

    async def downloaded(proxy, path):
        item = (await proxy.adownload_files([path]))[0]
        require(not item.error and item.content is not None, "Cannot download " + path)
        return item.content

    async def fixture(user, index):
        project, run, thread = (str(uuid4()) for _ in range(3))
        context = SimpleNamespace(user_id=user, project_id=project, run_id=run,
            task_authorized=True, shared_write_authorized=True, read_only_scope=False)
        async with session_factory() as session:
            session.add(WorkspaceProject(id=project, user_id=user, name="Phase 24 acceptance"))
            await session.flush()
            session.add(Thread(id=thread, user_id=user, project_id=project))
            await session.flush()
            session.add(Run(id=run, user_id=user, thread_id=thread, status="running", queue_sequence=1,
                            input_json={"project_id": project}))
            await session.flush()
            session.add(WorkspaceTaskAuthorization(run_id=run, user_id=user, project_id=project,
                base_version_id=str(uuid4()), scope={"shared_write_authorized": True},
                status="approved", expires_at=datetime.now(timezone.utc) + timedelta(hours=2)))
            await session.commit()
        owner = hashlib.sha256(user.encode()).hexdigest()
        project_root = Path(config.workspace_storage_dir).resolve() / owner / project
        dirs = {}
        for name in ("inputs", "formal", "candidate"):
            path = project_root / name
            path.mkdir(parents=True, exist_ok=False)
            os.chown(path, 1000, 1000)
            path.chmod(0o700)
            dirs[name + "_dir"] = str(path)
        Path(dirs["formal_dir"], "guard.txt").write_text("original")
        manifest = {"user_id": user, "project_id": project, **dirs, "skills": []}
        contexts.append(context)
        manifests.append(manifest)
        return context, manifest

    try:
        await resources.initialize()
        require(resources.backend == "postgres", "Real PostgreSQL Store unavailable")
        for index in range(2):
            user = "phase24-" + report["acceptance_id"] + "-" + str(index)
            owned_users.append(user)
            async with session_factory() as session:
                session.add(User(id=user, display_name="Isolated sandbox acceptance"))
                await session.commit()
        c1, m1 = await fixture(owned_users[0], 0)
        c2, m2 = await fixture(owned_users[0], 1)
        c3, m3 = await fixture(owned_users[1], 2)
        passed("real_postgres_authorization_fixtures")
        first_instance = None
        async with manager.task(c1, m1) as proxy:
            state = _task.get()
            stale_snapshot = dict(state)
            first_instance = state["instance_id"]
            report["first_instance"] = first_instance
            # Trusted observation through SDK, outside the confined task: /sys
            # is intentionally unreadable by project payloads.
            observed = await state["backend"].sandbox.commands.run(
                "cat /sys/fs/cgroup/memory.max; cat /sys/fs/cgroup/cpu.max",
                opts=RunCommandOpts(uid=1000, gid=1000))
            require(observed.exit_code == 0 and "1073741824" in observed.text,
                    "Memory limit is not 1 GiB")
            cpu = observed.text.strip().splitlines()[-1].split()
            require(len(cpu) == 2 and cpu[0] != "max" and int(cpu[0]) == int(cpu[1]), "CPU limit is not one core")
            passed("real_resource_1cpu_1gib", cgroup=observed.text.strip())
            files = {"main.tex": (r"\documentclass[UTF8,fontset=fandol]{ctexart}" "\n"
                r"\usepackage{graphicx}\begin{document}用户级持久沙箱真实中文验收。\cite{smoke}" "\n"
                r"\includegraphics[width=1cm]{figure.png}\bibliographystyle{plain}\bibliography{refs}" "\n"
                r"\immediate\write18{touch shell-escaped}\end{document}").encode(),
                "refs.bib": b"@article{smoke,author={Sandbox, Acceptance},title={Phase24 Bibliography},journal={Offline},year={2026}}\n",
                "figure.png": png_pixel()}
            uploads = await proxy.aupload_files([((await proxy.amap_path(name)), data) for name, data in files.items()])
            require(not any(item.error for item in uploads), "Real upload failed")
            result = await proxy.aexecute("latexmk -norc -xelatex -interaction=nonstopmode -halt-on-error -file-line-error -latexoption=-no-shell-escape main.tex", timeout=60)
            (artifacts / "compile.log").write_text(result.output, encoding="utf-8")
            require(result.exit_code == 0, "Chinese XeLaTeX compilation failed; inspect compile.log")
            pdf = await downloaded(proxy, await proxy.amap_path("main.pdf"))
            require(pdf.startswith(b"%PDF"), "Missing PDF")
            (artifacts / "preview.pdf").write_bytes(pdf)
            bbl = await downloaded(proxy, await proxy.amap_path("main.bbl"))
            require(b"phase24 bibliography" in bbl.lower(), "Bibliography missing")
            await command(proxy, "test ! -e shell-escaped")
            passed("real_chinese_xelatex_bib_png_1gib", pdf_bytes=len(pdf))
            await command(proxy, "printf persistent > /workspace/shared/persistent.txt")
            formal_guard = await proxy.amap_path("/workspace/formal/guard.txt")
            await command(proxy, "test \"$(cat " + shlex.quote(formal_guard) + ")\" = original")
            await command(proxy, "printf changed > " + shlex.quote(formal_guard), success=False)
            # An adjacent project exists in the same physical volume but is not in this task's scope.
            await command(proxy, "cat " + shlex.quote("/workspace/projects/" + c2.project_id + "/formal/guard.txt"), success=False)
            await command(proxy, "ln -s /workspace/projects/" + c2.project_id + "/formal/guard.txt cross-project-link")
            await command(proxy, "cat cross-project-link", success=False)
            passed("project_scope_readonly_and_symlink_isolation")
            result = await command(proxy, "sleep 500 > background.log 2>&1 & echo $!")
            pid = int(result.output.strip().splitlines()[-1])
            passed("background_process_started", pid=pid)
            before = await manager.status(c1)
            print("WAIT real 60 second lease renewal", flush=True)
            await asyncio.sleep(63)
            after = await manager.status(c1)
            report["heartbeat_observation"] = {"before": before, "after": after,
                "remaining_seconds": after["lease_expires_at"] - time.time()}
            save()
            require(after["lease_expires_at"] > before["lease_expires_at"] + 50, "60 second heartbeat did not renew")
            # Observation starts after compilation, at an arbitrary phase of
            # the 60-second heartbeat. A live 660-second lease has 600–660
            # seconds remaining between renewals, allowing five seconds IO.
            require(595 <= after["lease_expires_at"] - time.time() <= 660, "Active lease is outside its renewal interval")
            passed("real_60_second_heartbeat_660_second_lease")
        async with manager.task(c2, m2) as proxy:
            require(_task.get()["instance_id"] == first_instance, "Same user cross-project did not reuse instance")
            await command(proxy, "test \"$(cat /workspace/shared/persistent.txt)\" = persistent")
            observed = await _task.get()["backend"].sandbox.commands.run(
                shlex.join(["/usr/bin/python3", "-c", "from pathlib import Path; p=Path('/proc/" + str(pid) + "/stat'); assert not p.exists() or p.read_text().rsplit(')',1)[1].split()[0]=='Z'"]),
                opts=RunCommandOpts(uid=1000, gid=1000))
            require(observed.exit_code == 0, "Background process survived task cleanup")
            passed("cross_run_cross_project_reuse_shared_persistence_and_process_cleanup")
        async with manager.task(c3, m3) as proxy:
            require(_task.get()["instance_id"] != first_instance, "Different user reused same instance")
            await command(proxy, "cat /workspace/shared/persistent.txt", success=False)
            passed("different_user_instance_and_shared_isolation")
        # A fresh manager and freshly opened Store prove persistence beyond process-local handles.
        await resources.close()
        await resources.initialize()
        manager = PersistentSandboxManager(resources, config)
        before = await manager.status(c1)
        await asyncio.sleep(2)
        after = await manager.status(c1)
        require(before == after, "Read-only status polling touched lifecycle or activity")
        passed("store_reconnect_binding_and_status_poll_no_activity")
        async with manager.task(c1, m1) as proxy:
            require(_task.get()["instance_id"] == first_instance, "Store reconnect lost instance binding")
            child_id, lease_token = str(uuid4()), str(uuid4())
            child = SimpleNamespace(**{**vars(c1), "run_id": child_id, "task_group_id": c1.run_id,
                "subtask_id": child_id, "subtask_lease_token": lease_token,
                "output_dir": f"/tasks/{c1.run_id}/{child_id}/output"})
            async with session_factory() as session:
                parent = await session.get(Run, c1.run_id)
                session.add(AgentSubtask(id=child_id, parent_run_id=c1.run_id, tool_call_id=child_id,
                    user_id=c1.user_id, project_id=c1.project_id, thread_id=parent.thread_id,
                    status="running", checkpoint_ns=child_id, output_dir=child.output_dir,
                    lease_token=lease_token, lease_until=datetime.now(timezone.utc) + timedelta(minutes=5),
                    deadline=datetime.now(timezone.utc) + timedelta(minutes=5)))
                await session.commit()
            sibling = root / "users" / hashlib.sha256(c1.user_id.encode()).hexdigest() / "tasks" / c1.run_id / "sibling" / "output"
            sibling.mkdir(parents=True, exist_ok=True)
            (sibling / "result.txt").write_text("sibling-private")
            async with manager.child_task(child) as cp:
                await command(cp, "printf child > result.txt")
                await command(cp, "printf forbidden > /workspace/shared/child-write", success=False)
                await command(cp, "cat /workspace/tasks/" + c1.run_id + "/sibling/output/result.txt", success=False)
            passed("real_durable_child_lease_output_write_and_sibling_isolation")
            child.subtask_lease_token = str(uuid4())
            try:
                async with manager.child_task(child):
                    raise AssertionError("Stale child lease accepted")
            except SandboxUnavailable:
                pass
            passed("stale_child_lease_rejected")
        # Recycle destroys only the current owned instance; shared storage must survive.
        await manager.recycle(c1)
        async with manager.task(c1, m1) as proxy:
            require(_task.get()["instance_id"] != first_instance, "Recycle did not create a new generation")
            token = _task.set(stale_snapshot)
            try:
                try:
                    await proxy.aexecute("printf stale-worker-must-not-execute")
                except SandboxUnavailable:
                    pass
                else:
                    raise AssertionError("A stale real generation snapshot was accepted")
            finally:
                _task.reset(token)
            passed("real_recycled_generation_stale_proxy_fenced")
            await command(proxy, "test \"$(cat /workspace/shared/persistent.txt)\" = persistent")
            passed("new_generation_retains_persistent_files")
        async with manager.task(c1, m1) as proxy:
            operation = asyncio.create_task(proxy.aexecute(
                "sleep 30; printf late > /workspace/shared/must-not-replay.txt", timeout=60))
            await asyncio.sleep(1)
            require(not operation.done(), "Cancellation probe finished unexpectedly")
            operation.cancel()
            try:
                await operation
            except asyncio.CancelledError:
                pass
            try:
                await proxy.aexecute("printf forbidden")
            except SandboxUnavailable:
                pass
            else:
                raise AssertionError("Quarantined task accepted another command")
            records = await resources.store.asearch(("sandbox", "operations", c1.user_id, c1.run_id), limit=100)
            require(any(row.value.get("status") == "unknown" for row in records), "Unknown operation was not persisted")
            passed("real_cancelled_unknown_command_quarantine_no_retry")
        async with manager.task(c1, m1) as proxy:
            await command(proxy, "test ! -e /workspace/shared/must-not-replay.txt")
            passed("unknown_command_instance_destroyed_no_late_mutation")
        if idle_seconds >= 905:
            print("WAIT real 15 minute idle collection (polling does not renew)", flush=True)
            begin = time.monotonic()
            while time.monotonic() - begin < idle_seconds:
                await manager.status(c1)
                await asyncio.sleep(min(30, idle_seconds - (time.monotonic() - begin)))
            recycled = await manager.reap_idle()
            require((await manager.status(c1))["state"] == "absent", "15 minute idle collection failed")
            passed("real_15_minute_idle_collection", elapsed_seconds=time.monotonic() - begin, recycled=recycled)
        else:
            report["checks"].append({"name": "real_15_minute_idle_collection", "status": "not_run", "reason": "requires --idle-seconds 905"})
        report["checks"].append({"name": "network_failure_unknown_command_no_replay", "status": "not_run", "reason": "requires controlled transport disruption; no simulation substituted"})
    finally:
        errors = []
        for context in contexts:
            try:
                await manager.recycle(context)
            except Exception as exc:
                errors.append(type(exc).__name__ + ": " + str(exc))
        report["cleanup"] = {"confirmed": not errors, "errors": errors,
            "database_and_storage": "isolated acceptance fixtures retained for audit"}
        await resources.close()
        await engine.dispose()
        await lease_engine.dispose()
        save()
        require(not errors, "Could not confirm cleanup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--idle-seconds", type=int, default=0)
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"acceptance_id": uuid4().hex, "status": "running", "checks": []}
    try:
        asyncio.run(acceptance(report, output, args.idle_seconds))
        report["status"] = "partial" if any(x["status"] != "passed" for x in report["checks"]) else "passed"
        code = 0
    except BaseException as exc:
        secret = os.environ.get("SANDBOX_API_KEY", "")
        message = str(exc)
        if secret:
            message = message.replace(secret, "<redacted>")
        report.update(status="failed", error={"type": type(exc).__name__, "message": message})
        print("FAIL " + type(exc).__name__ + ": " + message, flush=True)
        code = 1
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
