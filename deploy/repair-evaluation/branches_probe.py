"""Bounded context/memory regression in a fresh synthetic project, separate from 18 goals."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx

from base_probe import BASE, COMPOSE, Probe
from live_probe import now


def main():
    probe = Probe("branches")
    if probe.path.exists():
        raise FileExistsError(f"Refuse to overwrite {probe.path}")
    try:
        probe.setup()
        probe.memory()
        tid = probe.thread()
        probe.compact(tid, "short_context")
        seeded = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "api", "python",
            "/evaluation/context_seed.py", probe.uid, tid], capture_output=True, timeout=90)
        probe.data["context_seed"] = {"returncode": seeded.returncode,
            "stdout": seeded.stdout.decode("utf-8", errors="replace")[-1500:],
            "stderr": seeded.stderr.decode("utf-8", errors="replace")[-1500:]}
        probe.check("context:synthetic_seed", seeded.returncode == 0)
        if seeded.returncode == 0:
            context = probe.compact(tid, "long_context")
            summary = context.get("summary") or {}
            body = json.dumps(summary, ensure_ascii=False)
            probe.check("context:constraints_retained", "8GB" in body and "42" in body)
            sources = summary.get("sources", [])
            if sources:
                read = probe.req("GET", f"/threads/{tid}/context/read", params={"reference": sources[0]["reference"]})
                probe.check("context:original_verified", read.get("verified") is True)
            else:
                probe.check("context:original_verified", False, reason="No source reference to read")
        entry = probe.req("GET", f"/memory/entries/{probe.memory_id}")
        probe.req("POST", f"/memory/entries/{probe.memory_id}/forget", json={"base_revision": entry["revision"], "idempotency_key": str(uuid4())})
        recall = probe.req("POST", "/memory/search", json={"project_id": probe.pid, "query": "实验显存和种子"})
        probe.check("memory:forget_excluded", all(value["id"] != probe.memory_id for value in recall["entries"]))
        before = probe.req("GET", f"/threads/{tid}/messages")
        subprocess.run(["docker", "compose", "-f", str(COMPOSE), "restart", "api"], check=True, capture_output=True, timeout=60)
        for _ in range(45):
            try:
                probe.req("GET", "/health")
                break
            except Exception:
                time.sleep(1)
        after = probe.req("GET", f"/threads/{tid}/messages")
        probe.check("context:restart_same_messages", before["messages"] == after["messages"],
                    fixture="directly seeded synthetic checkpoint, not normal API traffic")
        probe.check("memory:forget_after_restart", probe.req("GET", f"/memory/entries/{probe.memory_id}")["status"] == "forgotten")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=30) as other:
            other.post("/api/v2/auth/register", json={"username": "repair_foreign_" + uuid4().hex[:10], "password": uuid4().hex}).raise_for_status()
            response = other.get(f"/api/v2/threads/{tid}/context")
            probe.check("context:cross_user_denied", response.status_code == 404, status=response.status_code)
        probe.data["finished_at"] = now()
        probe.save()
    finally:
        probe.client.close()


if __name__ == "__main__":
    main()
