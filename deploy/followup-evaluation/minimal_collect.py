"""Read-only persistence and source evidence for the minimal repair regression."""
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/minimal-retest-2026-11-03"
DOCKER = r"D:\java\Docker\resources\bin\docker.exe"


def query(sql):
    text = subprocess.check_output([DOCKER, "exec", "paper-minimal-retest-20261103-postgres-1",
        "psql", "-U", "smoke", "-d", "followup_acceptance", "-t", "-A", "-c", sql], encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


report = {
    "papers": query("SELECT json_build_object('paper_id',p.paper_id,'status',p.status,'error',p.error,'chunks',count(c.chunk_id)) FROM app.papers p LEFT JOIN app.chunks c USING(paper_id) GROUP BY p.paper_id"),
    "relations": query("SELECT json_build_object('type',relation_type,'edges',count(*)) FROM app.paper_relations GROUP BY relation_type"),
    "dpr_provenance": query("SELECT json_build_object('improvement_edges',count(*),'edges_with_multiple_descriptions',count(*) FILTER (WHERE jsonb_array_length(COALESCE(metadata->'sources'->'3e67fc1a9977715acf722d85f0b7d124b03715e975f6310a4d6c12094190912f','[]'::jsonb))>1)) FROM app.paper_relations WHERE relation_type='IMPROVES_ON' AND metadata->'sources' ? '3e67fc1a9977715acf722d85f0b7d124b03715e975f6310a4d6c12094190912f'"),
    "runs": query("SELECT json_build_object('id',id,'thread_id',thread_id,'status',status,'output',output,'error',error) FROM app.runs ORDER BY created_at"),
    "events": query("SELECT json_build_object('run_id',run_id,'seq',seq,'type',type,'payload',payload) FROM app.events WHERE type LIKE 'intent.%' OR type='subtask.updated' ORDER BY run_id,seq"),
}
paths = ["backend/app/agent/intent/contracts.py", "backend/app/agent/intent/router.py",
    "backend/app/agent/runtime/core.py", "backend/app/config.py", "backend/app/repositories/paper.py",
    "backend/app/services/vector_store.py"]
hashes = {path: hashlib.sha256(ROOT.joinpath(path).read_bytes()).hexdigest() for path in paths}
snapshot = OUT / "source-hashes.json"
if snapshot.exists():
    report["source_unchanged_since_snapshot"] = json.loads(snapshot.read_text(encoding="utf-8")) == hashes
else:
    snapshot.write_text(json.dumps(hashes, indent=2), encoding="utf-8")
    report["source_unchanged_since_snapshot"] = None
OUT.joinpath("persisted.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"papers": report["papers"], "runs": [{"id": row["id"], "status": row["status"]} for row in report["runs"]]}))
