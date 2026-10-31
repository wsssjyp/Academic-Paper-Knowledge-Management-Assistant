"""Explicit isolated HTTP acceptance probe. Default prints a plan and does no IO.

Never runs a migration, deletes history, enables a flag or switches deployment.
Set CONTEXT_ACCEPTANCE_TOKEN to an isolated user's bearer token for --execute.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import httpx


async def probe(args):
    checks = []
    token = os.environ.get("CONTEXT_ACCEPTANCE_TOKEN")
    if not token:
        raise SystemExit("CONTEXT_ACCEPTANCE_TOKEN is required for explicit execution")
    headers = {"Authorization": "Bearer " + token}
    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), headers=headers, timeout=30) as client:
        prefix = f"/api/v2/threads/{args.thread_id}/context"
        response = await client.get(prefix)
        response.raise_for_status()
        state = response.json()
        checks.append({"check": "feature_enabled", "passed": state.get("enabled") is True})
        if not state.get("enabled"):
            return {"passed": False, "checks": checks, "note": "No mutation performed; isolated deployment is disabled"}
        if args.reference:
            source = await client.get(prefix + "/read", params={"reference": args.reference})
            source.raise_for_status()
            checks.append({"check": "stable_source_read", "passed": source.json().get("verified") is True})
            forged = await client.get(prefix + "/read", params={"reference": args.reference + "corrupt"})
            checks.append({"check": "corrupt_reference_rejected", "passed": 400 <= forged.status_code < 500})
        if args.forbidden_thread:
            denied = await client.get(f"/api/v2/threads/{args.forbidden_thread}/context")
            checks.append({"check": "foreign_thread_denied", "passed": denied.status_code in {403, 404}})
        if args.compact:
            payload = {"idempotency_key": "context-acceptance-" + str(uuid4())}
            queued = await client.post(prefix + "/compact", json=payload)
            queued.raise_for_status()
            run = queued.json()
            duplicate = await client.post(prefix + "/compact", json=payload)
            duplicate.raise_for_status()
            checks.append({"check": "queue_idempotency", "passed": duplicate.json()["id"] == run["id"]})
            checks.append({"check": "no_user_message", "passed": run.get("user_message_id") is None})
            deadline = time.monotonic() + args.timeout
            while run["status"] in {"queued", "running"} and time.monotonic() < deadline:
                await asyncio.sleep(1)
                latest = await client.get(f"/api/v2/runs/{run['id']}")
                latest.raise_for_status()
                run = latest.json()
            checks.append({"check": "compaction_completed_or_recoverable", "passed": run["status"] == "completed" or
                (run["status"] == "waiting_for_input" and run.get("state", {}).get("interrupt", {}).get("type") == "context_recovery"),
                "run_id": run["id"], "status": run["status"]})
        refreshed = await client.get(prefix)
        refreshed.raise_for_status()
        checks.append({"check": "persistent_projection", "passed": isinstance(refreshed.json().get("events", []), list)})
    return {"passed": all(item["passed"] for item in checks), "checks": checks,
        "limits": "HTTP probe does not certify model summary quality, Qdrant recall, SQL locks or cost savings"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--thread-id", required=True, help="Explicit isolated acceptance conversation")
    parser.add_argument("--reference", help="Known stable reference from the isolated conversation")
    parser.add_argument("--forbidden-thread", help="Known conversation owned by a different isolated user")
    parser.add_argument("--compact", action="store_true", help="Explicitly enqueue a maintenance Run")
    parser.add_argument("--execute", action="store_true", help="Actually call the selected isolated application")
    parser.add_argument("--timeout", type=int, default=60, choices=range(1, 301))
    parser.add_argument("--report", help="Optional JSON report path; excludes tokens and message content")
    args = parser.parse_args()
    report = asyncio.run(probe(args)) if args.execute else {
        "mode": "plan_only", "base_url": args.base_url, "thread_id": args.thread_id,
        "checks": ["feature/state", "optional source integrity", "optional cross-user denial",
                   "optional explicit queued compaction/idempotency", "persistent state after refresh"],
        "mutations": ["enqueue compaction"] if args.compact else [],
        "note": "No network, migration, backfill, deletion or deployment operation was executed"}
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    if args.execute and not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
