"""Controlled real transport interruption against an existing acceptance user.

Operator handshake: wait for READY, create <output>.arm, pause the dedicated
control-plane container for 30 seconds, unpause it, create <output>.resumed.
Only a Phase24 acceptance user's second slot is used; no production resources.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import shlex
from pathlib import Path
from types import SimpleNamespace


async def main(args):
    from sqlalchemy import select, text
    from app.config import settings
    from app.db import session_factory
    from app.models.orm import Run
    from app.models.workspace import WorkspaceTaskAuthorization
    from app.agent.resources import AgentResources
    from app.agent.sandbox.persistent import PersistentSandboxManager
    from app.agent.sandbox.manager import SandboxUnavailable

    output = Path(args.output)
    source = json.loads(Path(args.parent_report).read_text())
    assert "acceptance" in settings.postgres_url and "acceptance" in settings.sandbox_storage_root
    user = "phase24-" + source["acceptance_id"] + "-1"
    resources = AgentResources()
    await resources.initialize()
    manager = PersistentSandboxManager(resources)
    report = {"status": "running", "scope": "Real control-plane pause, PostgreSQL Store and SDK; no mocks",
        "user_id": user, "checks": [], "started_at": datetime.now(timezone.utc).isoformat()}
    def save():
        output.write_text(json.dumps(report, indent=2))
    save()
    async with session_factory() as session:
        assert await session.scalar(text("SELECT current_database()")) == "phase24_acceptance"
        run = await session.scalar(select(Run).where(Run.user_id == user, Run.status == "running"))
        assert run
        grant = await session.get(WorkspaceTaskAuthorization, run.id)
        assert grant and grant.status == "approved"
        project = grant.project_id
    owner = hashlib.sha256(user.encode()).hexdigest()
    base = Path(settings.workspace_storage_dir) / owner / project
    manifest = {"user_id": user, "project_id": project, "skills": [],
        **{name + "_dir": str(base / name) for name in ("inputs", "formal", "candidate")}}
    context = SimpleNamespace(user_id=user, project_id=project, run_id=run.id,
        task_authorized=True, shared_write_authorized=True, read_only_scope=False)
    arm, resumed = Path(str(output) + ".arm"), Path(str(output) + ".resumed")
    assert not arm.exists() and not resumed.exists()
    marker = "transport-" + source["acceptance_id"] + "-" + output.stem + ".txt"
    shell_marker = shlex.quote("/workspace/shared/" + marker)
    try:
        async with manager.task(context, manifest) as proxy:
            print("READY " + str(output), flush=True)
            async with asyncio.timeout(90):
                while not arm.exists():
                    await asyncio.sleep(.1)
            operation = asyncio.create_task(proxy.aexecute(
                f"printf started >> {shell_marker}; sleep 60; printf late >> {shell_marker}", timeout=20))
            try:
                await operation
            except (TimeoutError, ConnectionError) as exc:
                report["transport_error"] = type(exc).__name__
            else:
                raise AssertionError("The operator did not interrupt the live transport")
            rows = await resources.store.asearch(("sandbox", "operations", user, run.id), limit=100)
            assert any(row.value.get("status") == "unknown" for row in rows)
            try:
                await proxy.aexecute("printf must-not-execute")
            except SandboxUnavailable:
                pass
            else:
                raise AssertionError("Quarantine allowed a second command")
            report["checks"].append({"name": "real_transport_unknown_and_no_retry", "status": "passed"})
            save()
            async with asyncio.timeout(45):
                while not resumed.exists():
                    await asyncio.sleep(.1)
        async with manager.task(context, manifest) as proxy:
            item = (await proxy.adownload_files(["/workspace/shared/" + marker]))[0]
            assert not item.error and item.content == b"started", item
            report["checks"].append({"name": "destroyed_unknown_instance_single_execution_no_late_write", "status": "passed"})
        report["status"] = "passed"
    except BaseException as exc:
        report["status"] = "failed"
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        try:
            await manager.recycle(context)
            report["cleanup_confirmed"] = True
        finally:
            save()
            await resources.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-report", required=True)
    parser.add_argument("--output", required=True)
    asyncio.run(main(parser.parse_args()))
