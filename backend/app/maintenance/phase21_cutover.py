"""Explicit local-only Phase 21 maintenance; never called during startup.

First stop admission, API/worker and sandbox processes, reconcile every run and
unknown operation, then create the ID-only manifest with --dry-run. Apply the
same sealed manifest using --apply and a durable --progress report. PostgreSQL
commits last; external stages are idempotent and retry the same fixed scope.
No conversation content is exported. Work notes (including their overview)
are cleared; independent global profiles and all workspace facts are retained.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url

from app.config import settings
from app.agent.state import GRAPH_VERSION
from app.agent.memory.backends import ROOT_NOTE, PROJECT_PATH
from app.models.orm import Artifact, Event, Message, Run, Thread, ToolApproval, ToolOperation, User
from app.models.memory_updates import MemoryDocument, MemoryRevision, MemoryUpdateJob
from app.models.workspace import WorkspaceTaskAuthorization
from app.maintenance import phase20_cutover as previous

UnsafeCutover = previous.UnsafeCutover
FORMAT = "phase21-cutover-v1"
OLD_VERSIONS = frozenset({"legacy", "phase20-v1"})
NEW_VERSION = GRAPH_VERSION
TERMINAL = frozenset({"completed", "cancelled", "failed", "interrupted"})
OPERATION_TERMINAL = frozenset({"succeeded", "completed", "failed", "rejected", "cancelled"})
PRESERVED = ["users", "global_profile", "papers", "workspace_projects", "workspace_versions",
    "workspace_candidates", "workspace_materials", "workspace_sources", "workspace_skills"]


def assert_local(config=settings):
    url = make_url(config.postgres_url)
    if url.host not in {"localhost", "127.0.0.1", "::1"} or url.query:
        raise UnsafeCutover("Phase 21 cleanup requires a loopback local database without query overrides")


def assert_maintenance(proof, *, config=settings):
    assert_local(config)
    previous.assert_maintenance(proof, config=config)
    if proof.get("deployment_scope") not in {"local_development", "local_acceptance"}:
        raise UnsafeCutover("Maintenance proof must explicitly identify a local development/acceptance deployment")


async def observed_identity(session, config=settings):
    """Bind configured target to server-observed database identity as well."""
    row = (await session.execute(text("SELECT current_database(), oid, inet_server_addr()::text, "
        "inet_server_port(), current_setting('server_version_num') FROM pg_database "
        "WHERE datname = current_database()"))).one()
    if row[0] != make_url(config.postgres_url).database:
        raise UnsafeCutover("Connected database differs from configured maintenance target")
    return hashlib.sha256(previous._canonical([previous.database_identity(config), *row]).encode()).hexdigest()


def artifact_path(raw, *, config=settings):
    root = Path(config.artifact_dir).resolve()
    candidate = Path(raw).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise UnsafeCutover("Artifact path escapes the configured artifact directory")
    if candidate.exists() and not candidate.is_file():
        raise UnsafeCutover("Artifact cleanup only accepts individual files")
    return candidate


def artifact_digest(path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(manifest):
    payload = {k: v for k, v in manifest.items() if k != "sha256"}
    if manifest.get("format") != FORMAT or previous.seal_manifest(payload)["sha256"] != manifest.get("sha256"):
        raise UnsafeCutover("Manifest format or digest is invalid")
    # Reuse the reviewed fixed-ID invariants, substituting only the explicitly
    # allowed old versions. Never pass a phase21 manifest to phase20 apply.
    threads = manifest.get("threads", [])
    if any(t.get("graph_version") not in OLD_VERSIONS for t in threads):
        raise UnsafeCutover("Manifest contains an unknown or new graph version")
    if any(r.get("status") not in TERMINAL for r in manifest.get("runs", [])):
        raise UnsafeCutover("Manifest contains a nonterminal Run")
    previous.validate_manifest(previous.seal_manifest({**payload, "format": previous.FORMAT,
        "threads": [{**t, "graph_version": "legacy"} for t in threads]}))
    for name in ("memory_documents", "memory_revisions", "memory_jobs", "artifacts", "store_files", "tool_journals", "sandbox_journals", "compile_counters"):
        values = manifest.get(name, [])
        ids = [v.get("id") for v in values]
        if any(not isinstance(v, str) or not v for v in ids) or len(ids) != len(set(ids)):
            raise UnsafeCutover(f"Invalid {name} fixed identities")
    docs = {d["id"] for d in manifest.get("memory_documents", [])}
    for doc in manifest.get("memory_documents", []):
        if doc.get("path") != ROOT_NOTE and PROJECT_PATH.fullmatch(doc.get("path", "")) is None:
            raise UnsafeCutover("Unknown memory document path")
        match = PROJECT_PATH.fullmatch(doc["path"])
        if doc.get("project_id") != (match[1] if match else None):
            raise UnsafeCutover("Memory document project and path disagree")
    for file in manifest.get("store_files", []):
        if not file.get("user_id") or not note_key(file.get("key", "")):
            raise UnsafeCutover("Store file is outside the work-note route")
    if any(r.get("document_id") not in docs for r in manifest.get("memory_revisions", [])):
        raise UnsafeCutover("Revision is outside fixed memory documents")
    owners = {r["id"]: r["user_id"] for r in manifest.get("runs", [])}
    projects = {r["id"]: r.get("project_id") for r in manifest.get("runs", [])}
    for journal in [*manifest.get("tool_journals", []), *manifest.get("sandbox_journals", [])]:
        if journal.get("user_id") != owners.get(journal.get("run_id")) or not journal.get("key"):
            raise UnsafeCutover("Tool journal is outside the fixed Run scope")
    for counter in manifest.get("compile_counters", []):
        if (counter.get("user_id") != owners.get(counter.get("run_id"))
                or not counter.get("project_id") or counter["project_id"] != projects.get(counter["run_id"])):
            raise UnsafeCutover("Compile counter is outside the fixed Run/project scope")
    if manifest["memory_update_job_ids"] != sorted(j["id"] for j in manifest["memory_jobs"]):
        raise UnsafeCutover("Memory job cleanup identities disagree")
    for artifact in manifest.get("artifacts", []):
        if artifact.get("run_id") not in owners or artifact.get("user_id") != owners[artifact["run_id"]]:
            raise UnsafeCutover("Artifact is outside fixed Run scope")
    if not isinstance(manifest.get("observed_database_identity"), str):
        raise UnsafeCutover("Manifest lacks observed database identity")


async def _all(session, model, condition=None, *, lock=False):
    statement = select(model).order_by(model.id)
    if condition is not None:
        statement = statement.where(condition)
    if lock:
        statement = statement.with_for_update()
    return await previous._rows(session, statement)


def note_key(key):
    path = key if key.startswith("/memories/") else "/memories" + key
    return path == ROOT_NOTE or PROJECT_PATH.fullmatch(path) is not None


async def store_note_snapshot(session, store):
    files = []
    for user in await _all(session, User):
        namespace, offset = (user.id, "memory", "files"), 0
        while True:
            items = await store.asearch(namespace, limit=100, offset=offset)
            if any(tuple(item.namespace) != namespace for item in items):
                raise UnsafeCutover("Unexpected nested memory file namespace")
            for item in items:
                if note_key(item.key):
                    files.append({"id": user.id + ":" + hashlib.sha256(item.key.encode()).hexdigest(),
                        "user_id": user.id, "key": item.key,
                        "value_sha256": hashlib.sha256(previous._canonical(item.value).encode()).hexdigest()})
            if len(items) < 100:
                break
            offset += len(items)
    return sorted(files, key=lambda item: item["id"])


async def tool_journal_snapshot(store, runs, *, sandbox=False):
    entries = []
    for run in runs:
        namespace = (("sandbox", "operations", run["user_id"], run["id"]) if sandbox else
            (run["user_id"], "tool-execution", run["id"]))
        offset = 0
        while True:
            items = await store.asearch(namespace, limit=100, offset=offset)
            for item in items:
                if tuple(item.namespace) != namespace or not isinstance(item.value, dict) or item.value.get("status") != "completed":
                    raise UnsafeCutover("Unknown workspace tool side effect requires reconciliation")
                entries.append({"id": run["id"] + ":" + hashlib.sha256(item.key.encode()).hexdigest(),
                    "run_id": run["id"], "user_id": run["user_id"], "key": item.key,
                    "value_sha256": hashlib.sha256(previous._canonical(item.value).encode()).hexdigest()})
            if len(items) < 100:
                break
            offset += len(items)
    return sorted(entries, key=lambda item: item["id"])


async def compile_counter_snapshot(store, runs):
    result = []
    for run in runs:
        project_id = run.get("project_id")
        if not project_id:
            continue
        item = await store.aget((run["user_id"], "workspace", project_id, "compile_attempts"), run["id"])
        if item is not None:
            result.append({"id": run["id"], "run_id": run["id"], "user_id": run["user_id"],
                "project_id": project_id, "value_sha256": hashlib.sha256(previous._canonical(item.value).encode()).hexdigest()})
    return sorted(result, key=lambda item: item["id"])


async def _snapshot(session, store, *, config=settings, lock=False):
    all_threads = await _all(session, Thread, lock=lock)
    if any(t.graph_version not in OLD_VERSIONS | {NEW_VERSION} for t in all_threads):
        raise UnsafeCutover("Unknown graph version exists; cleanup selection is closed")
    threads = [t for t in all_threads if t.graph_version in OLD_VERSIONS]
    tids = [t.id for t in threads]
    runs = await _all(session, Run, Run.thread_id.in_(tids), lock=lock)
    if any(t.active_run_id for t in threads) or any(r.status not in TERMINAL for r in runs):
        raise UnsafeCutover("Reconcile and explicitly terminate every old Run before cleanup")
    rids = [r.id for r in runs]
    if await _all(session, Run, Run.parent_run_id.in_(rids) & ~Run.thread_id.in_(tids), lock=lock):
        raise UnsafeCutover("Cross-conversation child Run requires reconciliation")
    operations = await _all(session, ToolOperation, ToolOperation.run_id.in_(rids), lock=lock)
    if any(op.status not in OPERATION_TERMINAL for op in operations):
        raise UnsafeCutover("Unknown or pending tool side effects require reconciliation")
    run_entries = [{"id": r.id, "thread_id": r.thread_id, "user_id": r.user_id,
        "status": r.status, "project_id": (r.input_json or {}).get("project_id")} for r in runs]
    await previous.inspect_sandbox(store, run_entries)
    docs = await _all(session, MemoryDocument, lock=lock)
    revisions = await _all(session, MemoryRevision, lock=lock)
    jobs = await _all(session, MemoryUpdateJob, lock=lock)
    if any(job.status == "working" for job in jobs):
        raise UnsafeCutover("Working memory update jobs require reconciliation")
    artifacts = await _all(session, Artifact, Artifact.thread_id.in_(tids), lock=lock)
    entries = []
    for row in artifacts:
        path = artifact_path(row.path, config=config)
        entries.append({"id": row.id, "thread_id": row.thread_id, "run_id": row.run_id,
            "user_id": row.user_id, "path": str(path), "file_sha256": artifact_digest(path)})
    return {"threads": [{"id": t.id, "user_id": t.user_id, "graph_version": t.graph_version} for t in threads],
        "runs": run_entries, "checkpoint_threads": sorted(set(tids + rids)),
        "memory_update_job_ids": [j.id for j in jobs],
        "memory_documents": [{"id": d.id, "user_id": d.user_id, "project_id": d.project_id,
            "path": d.path, "revision": d.revision, "content_hash": d.content_hash} for d in docs],
        "memory_revisions": [{"id": r.id, "document_id": r.document_id,
            "revision": r.revision, "content_hash": r.content_hash, "status": r.status} for r in revisions],
        "store_files": await store_note_snapshot(session, store),
        "tool_journals": await tool_journal_snapshot(store, run_entries),
        "sandbox_journals": await tool_journal_snapshot(store, run_entries, sandbox=True),
        "compile_counters": await compile_counter_snapshot(store, run_entries),
        "memory_jobs": [{"id": j.id, "user_id": j.user_id, "project_id": j.project_id,
            "status": j.status} for j in jobs], "artifacts": entries}


async def build_manifest(session, store, proof, *, config=settings):
    assert_maintenance(proof, config=config)
    snapshot = await _snapshot(session, store, config=config)
    manifest = previous.seal_manifest({"format": FORMAT, "created_at": datetime.now(timezone.utc).isoformat(),
        "database_identity": previous.database_identity(config),
        "observed_database_identity": await observed_identity(session, config),
        "artifact_root": str(Path(config.artifact_dir).resolve()),
        "maintenance_proof_sha256": hashlib.sha256(previous._canonical(proof).encode()).hexdigest(),
        **snapshot, "preserved": PRESERVED,
        "counts": {key: len(value) for key, value in snapshot.items()}})
    validate_manifest(manifest)
    return manifest


async def assert_fixed_scope(session, store, manifest, *, config=settings):
    current = await _snapshot(session, store, config=config, lock=True)
    # Missing SQL objects and files are allowed only for idempotent resumption.
    # Anything added, reassigned, modified or newly active requires a new manifest.
    for key in ("threads", "runs", "memory_documents", "memory_revisions", "memory_jobs", "artifacts", "store_files", "tool_journals", "sandbox_journals", "compile_counters"):
        expected = {v["id"]: v for v in manifest[key]}
        for value in current[key]:
            prior = expected.get(value["id"])
            if key == "artifacts" and prior and value["file_sha256"] is None:
                prior = {**prior, "file_sha256": None}
            if value != prior:
                raise UnsafeCutover(f"Fixed {key} scope changed; generate a new reviewed manifest")
    # A moved Run is no longer found by old thread scope; verify IDs explicitly.
    for model, key in ((Thread, "threads"), (Run, "runs"), (Artifact, "artifacts")):
        expected = {v["id"]: v for v in manifest[key]}
        for row in await _all(session, model, model.id.in_(list(expected)), lock=True):
            prior = expected[row.id]
            if row.user_id != prior["user_id"] or (key != "threads" and row.thread_id != prior["thread_id"]):
                raise UnsafeCutover("Fixed identity moved outside the maintenance scope")


async def clear_notes_store(store, manifest):
    removed = 0
    fixed = {(file["user_id"], file["key"]) for file in manifest["store_files"]}
    # CompositeBackend strips /memories from paths before StoreBackend writes;
    # cover empty/prepared SQL notes and recorded historical key aliases too.
    for doc in manifest["memory_documents"]:
        for key in (doc["path"], doc["path"][len("/memories"):]):
            fixed.add((doc["user_id"], key))
    for user_id, key in sorted(fixed):
        namespace = (user_id, "memory", "files")
        if await store.aget(namespace, key) is not None:
            await store.adelete(namespace, key)
            removed += 1
    return removed


async def clear_tool_journals(store, manifest, *, sandbox=False):
    removed = 0
    for journal in manifest["sandbox_journals" if sandbox else "tool_journals"]:
        namespace = (("sandbox", "operations", journal["user_id"], journal["run_id"]) if sandbox else
            (journal["user_id"], "tool-execution", journal["run_id"]))
        if await store.aget(namespace, journal["key"]) is not None:
            await store.adelete(namespace, journal["key"])
            removed += 1
    return removed


async def clear_compile_counters(store, manifest):
    for counter in manifest["compile_counters"]:
        await store.adelete((counter["user_id"], "workspace", counter["project_id"], "compile_attempts"), counter["run_id"])
    return len(manifest["compile_counters"])


async def preflight_resources(resources, client, manifest, config):
    if not callable(getattr(resources.checkpointer, "aget_tuple", None)):
        raise UnsafeCutover("Checkpointer lacks a readable connectivity probe")
    await resources.checkpointer.aget_tuple({"configurable": {
        "thread_id": manifest["checkpoint_threads"][0] if manifest["checkpoint_threads"] else "phase21:probe",
        "checkpoint_ns": ""}})
    await resources.store.aget(("sandbox", "control"), "instances")
    await client.ping()
    await client.xrange(config.agent_run_stream, min="-", max="+", count=1)
    try:
        await client.xinfo_groups(config.agent_run_stream)
    except Exception as exc:
        # An empty installation has no stream/groups yet; all other failures
        # must stop before any irreversible external deletion.
        if "no such key" not in str(exc).lower():
            raise


def validate_progress_path(path, *, manifest_path, proof_path, config=settings):
    target = Path(path).resolve()
    reserved = {Path(manifest_path).resolve(), Path(proof_path).resolve()}
    root = Path(config.artifact_dir).resolve()
    if target in reserved or target.is_relative_to(root):
        raise UnsafeCutover("Progress output cannot overwrite manifest, proof or artifact storage")
    if target.with_suffix(target.suffix + ".tmp") in reserved:
        raise UnsafeCutover("Progress temporary output aliases maintenance inputs")
    return target


async def apply_manifest(session, resources, client, manifest, proof, *, config=settings, progress=None):
    assert_maintenance(proof, config=config)
    validate_manifest(manifest)
    if resources.backend != "postgres":
        raise UnsafeCutover("Persistent PostgreSQL Checkpoint/Store required")
    if (manifest["database_identity"] != previous.database_identity(config)
            or manifest["observed_database_identity"] != await observed_identity(session, config)):
        raise UnsafeCutover("Manifest belongs to a different database")
    if manifest.get("artifact_root") != str(Path(config.artifact_dir).resolve()):
        raise UnsafeCutover("Artifact root changed after manifest generation")
    if not callable(getattr(resources.checkpointer, "adelete_thread", None)):
        raise UnsafeCutover("Checkpointer lacks bounded thread deletion")
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('phase21:cutover', 0))"))
    await assert_fixed_scope(session, resources.store, manifest, config=config)
    await preflight_resources(resources, client, manifest, config)
    # Validate every file and shared file alias before the first external delete.
    for entry in manifest["artifacts"]:
        path = artifact_path(entry["path"], config=config)
        if path.exists() and artifact_digest(path) != entry["file_sha256"]:
            raise UnsafeCutover("Artifact contents changed after manifest generation")
    all_artifacts = await _all(session, Artifact, lock=True)
    selected = {a["id"] for a in manifest["artifacts"]}
    selected_paths = {a["path"] for a in manifest["artifacts"]}
    if any(a.id not in selected and str(Path(a.path).resolve()) in selected_paths for a in all_artifacts):
        raise UnsafeCutover("Artifact file is also referenced outside the fixed cleanup scope")
    report = {"manifest_sha256": manifest["sha256"], "stages": {}, "sql_committed": False}
    def record(stage, value):
        report["stages"][stage] = value
        if progress:
            progress(report)
    for thread_id in manifest["checkpoint_threads"]:
        await resources.checkpointer.adelete_thread(thread_id)
    record("checkpoint_threads", len(manifest["checkpoint_threads"]))
    record("store_keys", await previous.clear_scoped_store(resources.store, {**manifest, "runs": []})
        + await clear_notes_store(resources.store, manifest)
        + await clear_tool_journals(resources.store, manifest)
        + await clear_tool_journals(resources.store, manifest, sandbox=True)
        + await clear_compile_counters(resources.store, manifest))
    record("redis_entries", await previous.clean_queue(client, stream=config.agent_run_stream,
        group=config.agent_run_consumer_group, run_ids={r["id"] for r in manifest["runs"]}))
    files = 0
    for entry in manifest["artifacts"]:
        path = artifact_path(entry["path"], config=config)
        if path.exists():
            if artifact_digest(path) != entry["file_sha256"]:
                raise UnsafeCutover("Artifact contents changed during cleanup")
            path.unlink()
            files += 1
    record("artifact_files", files)
    tids, rids = [t["id"] for t in manifest["threads"]], [r["id"] for r in manifest["runs"]]
    ops = select(ToolOperation.id).where(ToolOperation.run_id.in_(rids))
    for model, condition in (
        (MemoryUpdateJob, MemoryUpdateJob.id.in_(manifest["memory_update_job_ids"])),
        (MemoryRevision, MemoryRevision.id.in_([r["id"] for r in manifest["memory_revisions"]])),
        (MemoryDocument, MemoryDocument.id.in_([d["id"] for d in manifest["memory_documents"]])),
        (ToolApproval, ToolApproval.operation_id.in_(ops)),
        (ToolOperation, ToolOperation.run_id.in_(rids)),
        (WorkspaceTaskAuthorization, WorkspaceTaskAuthorization.run_id.in_(rids)),
        (Event, Event.run_id.in_(rids)), (Artifact, Artifact.id.in_(list(selected))),
        (Message, Message.thread_id.in_(tids)), (Run, Run.id.in_(rids)), (Thread, Thread.id.in_(tids)),
    ):
        await session.execute(delete(model).where(condition))
    await session.flush()
    record("sql_prepared", {"threads": len(tids), "runs": len(rids), "notes": len(manifest["memory_documents"])})
    return report


async def main_async(args):
    from app.agent.resources import AgentResources
    from app.db import session_scope
    from app.services.redis_streams import redis_client
    proof = json.loads(Path(args.maintenance_proof).read_text(encoding="utf-8-sig"))
    assert_maintenance(proof)
    resources, client = AgentResources(), None
    target = (validate_progress_path(args.progress, manifest_path=args.apply,
        proof_path=args.maintenance_proof) if args.apply else None)
    latest = None
    def progress(report):
        nonlocal latest
        latest = report
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)
    try:
        await resources.initialize()
        if resources.backend != "postgres":
            raise UnsafeCutover("Persistent PostgreSQL resources required")
        async with session_scope() as session:
            if args.dry_run:
                manifest = await build_manifest(session, resources.store, proof)
                with Path(args.dry_run).open("x", encoding="utf-8") as handle:
                    json.dump(manifest, handle, ensure_ascii=False, indent=2)
                print(json.dumps({"dry_run": True, "sha256": manifest["sha256"], "counts": manifest["counts"]}))
            else:
                manifest = json.loads(Path(args.apply).read_text(encoding="utf-8-sig"))
                if target.exists():
                    prior = json.loads(target.read_text(encoding="utf-8"))
                    if prior.get("manifest_sha256") != manifest.get("sha256"):
                        raise UnsafeCutover("Progress output is bound to a different manifest")
                progress({"manifest_sha256": manifest.get("sha256"), "stages": {}, "sql_committed": False})
                client = redis_client()
                report = await apply_manifest(session, resources, client, manifest, proof, progress=progress)
        if args.apply:
            report["sql_committed"] = True
            progress(report)
            print(json.dumps(report))
    except BaseException as exc:
        if args.apply and latest is not None:
            progress({**latest, "sql_committed": False, "blocked": True, "failure_type": type(exc).__name__})
        raise
    finally:
        if client:
            await client.aclose()
        await resources.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", metavar="MANIFEST")
    action.add_argument("--apply", metavar="MANIFEST")
    parser.add_argument("--maintenance-proof", required=True)
    parser.add_argument("--progress", help="Durable stage report; required for --apply")
    args = parser.parse_args()
    if args.apply and not args.progress:
        parser.error("--apply requires --progress")
    try:
        asyncio.run(main_async(args))
    except UnsafeCutover as exc:
        parser.exit(2, f"Cutover refused: {exc}\n")


if __name__ == "__main__":
    main()
