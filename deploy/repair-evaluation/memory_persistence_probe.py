"""Read authority facts for a completed synthetic cohort; never treat text confirmation as persistence."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo


async def main(cohort):
    from sqlalchemy import select
    from app.config import settings
    from app.db import session_scope, close_db
    from app.models.structured_memory import StructuredMemoryEntry, StructuredMemoryEvidence, MemorySourceJob
    assert settings.postgres_url.endswith("/repair_acceptance")
    assert Path(cohort).name == cohort and cohort.endswith(".json")
    root = Path("/evaluation-output")
    source = json.loads((root / cohort).read_text(encoding="utf-8"))
    user_id, project_id = source["user_id"], source["project_id"]
    async with session_scope() as session:
        entries = (await session.scalars(select(StructuredMemoryEntry).where(
            StructuredMemoryEntry.user_id == user_id, StructuredMemoryEntry.project_id == project_id,
            StructuredMemoryEntry.content.contains("杉木-731")))).all()
        evidence_ids = {identifier for entry in entries for identifier in entry.evidence_ids}
        evidence = (await session.scalars(select(StructuredMemoryEvidence).where(
            StructuredMemoryEvidence.user_id == user_id, StructuredMemoryEvidence.id.in_(evidence_ids)))).all() if evidence_ids else []
        jobs = (await session.scalars(select(MemorySourceJob).where(
            MemorySourceJob.user_id == user_id, MemorySourceJob.project_id == project_id))).all()
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    result = {"observed_at": now.isoformat(), "cohort": cohort,
              "user_id": user_id, "project_id": project_id,
              "active_exact_code_exists": any(entry.status == "active" and (not entry.valid_until or entry.valid_until > now) for entry in entries),
              "entries": [{"id": entry.id, "content": entry.content, "status": entry.status,
                           "revision": entry.revision, "created_at": entry.created_at.isoformat(),
                           "evidence_ids": entry.evidence_ids} for entry in entries],
              "evidence": [{"id": item.id, "kind": item.kind, "source_id": item.source_id,
                            "excerpt": item.excerpt, "locator": item.locator} for item in evidence],
              "source_jobs": [{"source_event_id": job.source_event_id, "status": job.status,
                               "attempts": job.attempts, "error": job.error} for job in jobs],
              "scope": "Read-only PostgreSQL authority check; background model/embedding usage not observable here"}
    target = root / cohort.replace("live-", "memory-persistence-", 1)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"cohort": cohort, "active_exact_code_exists": result["active_exact_code_exists"], "matching_entry_count": len(entries)}))
    await close_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", required=True)
    args = parser.parse_args()
    asyncio.run(main(args.cohort))
