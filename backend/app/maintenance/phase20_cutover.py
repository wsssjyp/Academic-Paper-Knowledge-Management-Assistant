"""Bounded legacy conversation cutover, with an immutable ID-only manifest.

Run from backend with ACCEPT_NEW_RUNS=false and ENABLE_WORKERS=false, after
stopping every API/worker process that could still execute legacy work:

    python -m app.maintenance.phase20_cutover --dry-run legacy.json --maintenance-proof proof.json
    python -m app.maintenance.phase20_cutover --apply legacy.json --maintenance-proof proof.json

The proof is an operator attestation of independently checked deployment state,
not an automatic assertion that setting a flag stops processes. Required fields:
admission_paused, workers_stopped, sandbox_processes_isolated (true), verified_at
(UTC ISO datetime), admission_evidence, workers_evidence, sandbox_evidence
(nonempty strings), and sandbox_scope ("all_legacy"). No conversation content is
exported. Project drafts, accepted versions, skills and global user profiles remain.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import make_url

from app.config import settings
from app.models.orm import Artifact, Event, Message, Run, Thread, ToolApproval, ToolOperation
from app.models.workspace import WorkspaceTaskAuthorization
from app.models.memory_updates import MemoryUpdateJob

FORMAT = "phase20-cutover-v1"
TERMINAL = {"completed", "succeeded", "cancelled", "failed", "interrupted"}


class UnsafeCutover(RuntimeError):
    """A required cutover safety condition has not been established."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def database_identity(config=settings) -> str:
    url = make_url(config.postgres_url)
    # Credentials are neither exported nor involved in the identity; rotations
    # must not invalidate a reviewed manifest for the same physical database.
    identity = [url.host, url.port, url.database, config.postgres_schema, config.langgraph_schema]
    return hashlib.sha256(_canonical(identity).encode()).hexdigest()


def assert_maintenance(proof: dict, *, config=settings, now: datetime | None = None) -> None:
    if config.accept_new_runs or config.enable_workers:
        raise UnsafeCutover("Set ACCEPT_NEW_RUNS=false and ENABLE_WORKERS=false after stopping deployment processes")
    for flag in ("admission_paused", "workers_stopped", "sandbox_processes_isolated"):
        if proof.get(flag) is not True:
            raise UnsafeCutover(f"Maintenance proof is missing {flag}")
    for key in ("admission_evidence", "workers_evidence", "sandbox_evidence"):
        if not isinstance(proof.get(key), str) or not proof[key].strip():
            raise UnsafeCutover(f"Maintenance proof is missing concrete {key}")
    if proof.get("sandbox_scope") != "all_legacy":
        raise UnsafeCutover("Sandbox evidence must cover all legacy runs")
    try:
        verified = datetime.fromisoformat(proof["verified_at"].replace("Z", "+00:00"))
        if verified.tzinfo is None:
            raise ValueError("timezone required")
    except (KeyError, TypeError, ValueError) as exc:
        raise UnsafeCutover("Maintenance proof needs a timezone-aware verified_at") from exc
    age = ((now or datetime.now(timezone.utc)) - verified).total_seconds()
    if age < -60 or age > 3600:
        raise UnsafeCutover("Maintenance proof must have been verified within the last hour")


def seal_manifest(payload: dict) -> dict:
    return {**payload, "sha256": hashlib.sha256(_canonical(payload).encode()).hexdigest()}


def validate_manifest(manifest: dict) -> None:
    payload = {key: value for key, value in manifest.items() if key != "sha256"}
    if manifest.get("format") != FORMAT or seal_manifest(payload)["sha256"] != manifest.get("sha256"):
        raise UnsafeCutover("Manifest format or digest is invalid")
    threads = manifest.get("threads", [])
    runs = manifest.get("runs", [])
    thread_ids = {item.get("id") for item in threads}
    run_ids = {item.get("id") for item in runs}
    if None in thread_ids or None in run_ids or len(thread_ids) != len(threads) or len(run_ids) != len(runs):
        raise UnsafeCutover("Manifest has invalid or duplicate IDs")
    for item in threads:
        if item.get("graph_version") != "legacy" or not item.get("user_id"):
            raise UnsafeCutover("Manifest may include only legacy conversations")
    for item in runs:
        owners = {thread["id"]: thread["user_id"] for thread in threads}
        if (item.get("thread_id") not in thread_ids or item.get("status") not in TERMINAL
                or item.get("user_id") != owners.get(item.get("thread_id"))):
            raise UnsafeCutover("Manifest contains a foreign or nonterminal run")
    # No caller can add arbitrary checkpoint identities to a hand-edited manifest.
    expected = sorted(thread_ids | run_ids)
    if manifest.get("checkpoint_threads") != expected:
        raise UnsafeCutover("Checkpoint scope must match exactly the fixed legacy thread/run IDs")
    job_ids = manifest.get("memory_update_job_ids", [])
    if not isinstance(job_ids, list) or any(not isinstance(value, str) for value in job_ids) or len(set(job_ids)) != len(job_ids):
        raise UnsafeCutover("Manifest has invalid memory update job identities")


async def inspect_sandbox(store, runs: list[dict]) -> None:
    item = await store.aget(("sandbox", "control"), "instances")
    registry = getattr(item, "value", {}) if item else {}
    if not isinstance(registry, dict):
        raise UnsafeCutover("Sandbox registry is not readable")
    run_ids = {run["id"] for run in runs}
    affected_users = {run["user_id"] for run in runs}
    for instance_id, entry in registry.items():
        if not isinstance(entry, dict):
            raise UnsafeCutover("Sandbox registry contains an unknown reservation")
        if entry.get("run_id") in run_ids or entry.get("user_id") in affected_users:
            raise UnsafeCutover(f"Legacy sandbox reservation {instance_id} must be destroyed or isolated and reconciled first")


async def _rows(session, statement) -> list:
    return list((await session.execute(statement)).scalars().all())


async def build_manifest(session, store, proof: dict, *, config=settings) -> dict:
    assert_maintenance(proof, config=config)
    threads = await _rows(session, select(Thread).where(Thread.graph_version == "legacy").order_by(Thread.id))
    thread_ids = [row.id for row in threads]
    runs = await _rows(session, select(Run).where(Run.thread_id.in_(thread_ids)).order_by(Run.id)) if thread_ids else []
    if any(row.active_run_id for row in threads):
        raise UnsafeCutover("Legacy active-run identities must be reconciled before cutover")
    if any(row.status not in TERMINAL for row in runs):
        raise UnsafeCutover("Every legacy run must be explicitly terminated before cutover")
    run_ids = [row.id for row in runs]
    # Cross-thread children are never silently swept into a legacy deletion scope.
    if run_ids:
        children = await _rows(session, select(Run).where(Run.parent_run_id.in_(run_ids), ~Run.thread_id.in_(thread_ids)))
        if children:
            raise UnsafeCutover("Cross-conversation child runs require explicit reconciliation")
    run_entries = [{"id": row.id, "thread_id": row.thread_id, "user_id": row.user_id,
        "status": row.status, "project_id": (row.input_json or {}).get("project_id")} for row in runs]
    await inspect_sandbox(store, run_entries)
    job_scope = (MemoryUpdateJob.sources["run_id"].astext.in_(run_ids)
        | MemoryUpdateJob.source_event_id.in_([f"run:{run_id}:completed" for run_id in run_ids]))
    jobs = await _rows(session, select(MemoryUpdateJob).where(job_scope).order_by(MemoryUpdateJob.id)) if run_ids else []
    counts = {}
    for model, condition in (
        (Message, Message.thread_id.in_(thread_ids)), (Run, Run.id.in_(run_ids)),
        (Event, Event.run_id.in_(run_ids)), (Artifact, Artifact.thread_id.in_(thread_ids)),
        (ToolOperation, ToolOperation.run_id.in_(run_ids)),
        (WorkspaceTaskAuthorization, WorkspaceTaskAuthorization.run_id.in_(run_ids)),
    ):
        counts[model.__tablename__] = int(await session.scalar(select(func.count()).select_from(model).where(condition)))
    counts["memory_update_jobs"] = len(jobs)
    return seal_manifest({"format": FORMAT, "created_at": datetime.now(timezone.utc).isoformat(),
        "database_identity": database_identity(config),
        "maintenance_proof_sha256": hashlib.sha256(_canonical(proof).encode()).hexdigest(),
        "threads": [{"id": row.id, "user_id": row.user_id, "graph_version": row.graph_version} for row in threads],
        "runs": run_entries, "checkpoint_threads": sorted(set(thread_ids + run_ids)),
        "memory_update_job_ids": [row.id for row in jobs],
        "counts": counts,
        "preserved": ["users", "global_profile", "papers", "workspace_projects", "workspace_versions",
            "workspace_candidates", "workspace_materials", "workspace_sources", "workspace_skills", "memory_documents", "memory_revisions"],
    })


async def assert_fixed_scope(session, manifest: dict) -> None:
    validate_manifest(manifest)
    thread_ids = [item["id"] for item in manifest["threads"]]
    rows = await _rows(session, select(Thread).where(Thread.id.in_(thread_ids)).order_by(Thread.id).with_for_update())
    expected_threads = {item["id"]: item for item in manifest["threads"]}
    for row in rows:
        expected = expected_threads[row.id]
        if row.graph_version != "legacy" or row.user_id != expected["user_id"] or row.active_run_id:
            raise UnsafeCutover("Legacy thread scope changed after manifest generation")
    runs = await _rows(session, select(Run).where(Run.thread_id.in_(thread_ids)).order_by(Run.id).with_for_update())
    expected_runs = {item["id"]: item for item in manifest["runs"]}
    for row in runs:
        expected = expected_runs.get(row.id)
        if (expected is None or row.thread_id != expected["thread_id"] or row.user_id != expected["user_id"]
                or row.status != expected["status"] or row.status not in TERMINAL):
            raise UnsafeCutover("Run scope changed after manifest generation; create a new dry-run manifest")
    identified = await _rows(session, select(Run).where(Run.id.in_(list(expected_runs))).with_for_update())
    for row in identified:
        expected = expected_runs[row.id]
        if row.thread_id != expected["thread_id"] or row.user_id != expected["user_id"]:
            raise UnsafeCutover("Manifest run identity now belongs outside the legacy scope")
    # Missing records are allowed for idempotent recovery of a partially applied cutover.
    if expected_runs:
        external = await _rows(session, select(Run).where(Run.parent_run_id.in_(list(expected_runs)), ~Run.thread_id.in_(thread_ids)))
        if external:
            raise UnsafeCutover("A child run outside the fixed legacy scope exists")
    job_ids = manifest.get("memory_update_job_ids", [])
    jobs = await _rows(session, select(MemoryUpdateJob).where(MemoryUpdateJob.id.in_(job_ids)).with_for_update()) if job_ids else []
    for job in jobs:
        if ((job.sources or {}).get("run_id") not in expected_runs
                and job.source_event_id not in {f"run:{run_id}:completed" for run_id in expected_runs}):
            raise UnsafeCutover("Memory update job is not attributable to the fixed legacy runs")
    if expected_runs:
        new_jobs = await _rows(session, select(MemoryUpdateJob).where(
            MemoryUpdateJob.sources["run_id"].astext.in_(list(expected_runs))
            | MemoryUpdateJob.source_event_id.in_([f"run:{run_id}:completed" for run_id in expected_runs])))
        if any(job.id not in job_ids for job in new_jobs):
            raise UnsafeCutover("New legacy memory jobs appeared after manifest generation")


async def clean_queue(client, *, stream: str, group: str, run_ids: set[str]) -> int:
    removed = 0
    cursor = "-"
    while True:
        entries = await client.xrange(stream, min=cursor, max="+", count=200)
        if not entries:
            break
        for message_id, fields in entries:
            try:
                payload = json.loads(fields.get("payload", "{}"))
            except (TypeError, ValueError):
                continue  # Unrelated/malformed entries are never deleted speculatively.
            if isinstance(payload, dict) and payload.get("run_id") in run_ids:
                # Verify stream ID still identifies the same run before deletion.
                current = await client.xrange(stream, min=message_id, max=message_id, count=1)
                if not current:
                    continue
                try:
                    current_payload = json.loads(current[0][1].get("payload", "{}"))
                except (TypeError, ValueError):
                    continue
                if current_payload != payload:
                    raise UnsafeCutover("Redis entry changed during cleanup")
                try:
                    await client.xack(stream, group, message_id)
                except Exception as exc:
                    if "NOGROUP" not in str(exc):
                        raise
                removed += int(await client.xdel(stream, message_id))
        cursor = "(" + str(entries[-1][0])
    return removed


async def clear_scoped_store(store, manifest: dict) -> int:
    removed = 0
    for thread in manifest["threads"]:
        user_id, thread_id = thread["user_id"], thread["id"]
        for namespace, key in (
            ((user_id, "memory", "thread", thread_id), "summary"),
            ((user_id, "memory", "thread", thread_id), "profile"),
            ((user_id, "memory", "suggestions", thread_id), "items"),
        ):
            if await store.aget(namespace, key) is not None:
                await store.adelete(namespace, key)
                removed += 1
    # Sandbox operation journals are run-scoped; remove only fixed legacy keys.
    for run in manifest["runs"]:
        namespace = ("sandbox", "operations", run["user_id"], run["id"])
        seen = set()
        while True:
            items = await store.asearch(namespace, limit=100, offset=0)
            exact = [item for item in items if tuple(item.namespace) == namespace]
            if len(exact) != len(items):
                raise UnsafeCutover("Unexpected nested sandbox operation namespace")
            if not exact:
                break
            for item in exact:
                if item.key in seen:
                    raise UnsafeCutover("Sandbox Store deletion did not make progress")
                seen.add(item.key)
                await store.adelete(namespace, item.key)
                removed += 1
    return removed


async def apply_manifest(session, resources, client, manifest: dict, proof: dict, *, config=settings) -> dict:
    assert_maintenance(proof, config=config)
    validate_manifest(manifest)
    if resources.backend != "postgres":
        raise UnsafeCutover("Cutover requires persistent PostgreSQL Checkpoint/Store")
    if manifest.get("database_identity") != database_identity(config):
        raise UnsafeCutover("Manifest belongs to a different database")
    if not callable(getattr(resources.checkpointer, "adelete_thread", None)):
        raise UnsafeCutover("Checkpointer cannot delete bounded thread identities")
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('phase20:cutover', 0))"))
    await assert_fixed_scope(session, manifest)
    await inspect_sandbox(resources.store, manifest["runs"])
    # Each external deletion is independently idempotent. SQL commits last so a
    # crash can rerun the same manifest without reconstructing old conversations.
    for thread_id in manifest["checkpoint_threads"]:
        await resources.checkpointer.adelete_thread(thread_id)
    store_keys = await clear_scoped_store(resources.store, manifest)
    queue_entries = await clean_queue(client, stream=config.agent_run_stream,
        group=config.agent_run_consumer_group, run_ids={run["id"] for run in manifest["runs"]})
    thread_ids = [item["id"] for item in manifest["threads"]]
    run_ids = [item["id"] for item in manifest["runs"]]
    operations = select(ToolOperation.id).where(ToolOperation.run_id.in_(run_ids))
    for model, condition in (
        (MemoryUpdateJob, MemoryUpdateJob.id.in_(manifest.get("memory_update_job_ids", []))),
        (ToolApproval, ToolApproval.operation_id.in_(operations)),
        (ToolOperation, ToolOperation.run_id.in_(run_ids)),
        (WorkspaceTaskAuthorization, WorkspaceTaskAuthorization.run_id.in_(run_ids)),
        (Event, Event.run_id.in_(run_ids)), (Artifact, Artifact.thread_id.in_(thread_ids)),
        (Message, Message.thread_id.in_(thread_ids)), (Run, Run.id.in_(run_ids)),
        (Thread, Thread.id.in_(thread_ids)),
    ):
        await session.execute(delete(model).where(condition))
    await session.flush()
    return {"manifest_sha256": manifest["sha256"], "threads": len(thread_ids), "runs": len(run_ids),
        "checkpoint_threads": len(manifest["checkpoint_threads"]), "store_keys": store_keys,
        "queue_entries": queue_entries, "counts_are_manifest_scope": True}


async def main_async(args) -> None:
    from app.agent.resources import AgentResources
    from app.db import session_scope
    from app.services.redis_streams import redis_client
    proof = json.loads(Path(args.maintenance_proof).read_text(encoding="utf-8-sig"))
    assert_maintenance(proof)
    resources = AgentResources()
    client = None
    try:
        await resources.initialize()  # No MCP, model, main graph or sandbox initialization.
        if resources.backend != "postgres":
            raise UnsafeCutover("Persistent PostgreSQL resources required")
        async with session_scope() as session:
            if args.dry_run:
                manifest = await build_manifest(session, resources.store, proof)
                with Path(args.dry_run).open("x", encoding="utf-8") as handle:
                    json.dump(manifest, handle, ensure_ascii=False, indent=2)
                print(json.dumps({"dry_run": True, "manifest": str(Path(args.dry_run).resolve()),
                    "counts": manifest["counts"], "sha256": manifest["sha256"]}, ensure_ascii=False))
            else:
                manifest = json.loads(Path(args.apply).read_text(encoding="utf-8-sig"))
                client = redis_client()
                report = await apply_manifest(session, resources, client, manifest, proof)
        # Report only after session_scope successfully commits.
        if args.apply:
            print(json.dumps(report, ensure_ascii=False))
    finally:
        if client is not None:
            await client.aclose()
        await resources.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", metavar="MANIFEST")
    action.add_argument("--apply", metavar="MANIFEST")
    parser.add_argument("--maintenance-proof", required=True, metavar="JSON")
    args = parser.parse_args()
    try:
        asyncio.run(main_async(args))
    except UnsafeCutover as exc:
        parser.exit(2, f"Cutover refused: {exc}\n")


if __name__ == "__main__":
    main()
