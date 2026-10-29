"""Explicit, resumable maintenance. Nothing here runs at application startup."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from uuid import uuid4

logger = logging.getLogger(__name__)


def legacy_chunks(content: str, *, max_chars=4000) -> list[dict]:
    """Keep provenance locations exact; import candidates never assert old prose."""
    result = []
    for start in range(0, len(content), max_chars):
        text = content[start:start + max_chars]
        if text.strip():
            result.append({"content": text, "position": {"start": start, "end": start + len(text)},
                           "hash": hashlib.sha256(text.encode()).hexdigest()})
    return result


def _cursor_encode(value: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode()


def _cursor_decode(value: str | None) -> dict:
    if not value:
        return {"as_of": datetime.now(timezone.utc).isoformat()}
    try:
        decoded = json.loads(base64.urlsafe_b64decode(value).decode())
        datetime.fromisoformat(decoded["as_of"])
        if decoded.get("time"):
            datetime.fromisoformat(decoded["time"])
        return decoded
    except Exception as exc:
        raise ValueError("Invalid historical import cursor") from exc


async def preview_import(user_id: str, project_id: str, *, cursor=None, limit=20) -> dict:
    from sqlalchemy import and_, or_, select
    from app.db import session_scope
    from app.models.memory_updates import MemoryDocument, MemoryRevision
    from app.repositories.memory_updates import require_project
    token = _cursor_decode(cursor)
    as_of = datetime.fromisoformat(token["as_of"])
    query = select(MemoryRevision).join(MemoryDocument,
        MemoryRevision.document_id == MemoryDocument.id).where(
        MemoryDocument.user_id == user_id, MemoryDocument.project_id == project_id,
        MemoryRevision.status == "committed", MemoryRevision.created_at <= as_of)
    if token.get("time"):
        after = datetime.fromisoformat(token["time"])
        query = query.where(or_(MemoryRevision.created_at > after,
            and_(MemoryRevision.created_at == after, MemoryRevision.id > token["id"])))
    bounded = max(1, min(limit, 100))
    async with session_scope() as session:
        await require_project(session, user_id, project_id)
        rows = list(await session.scalars(query.order_by(MemoryRevision.created_at, MemoryRevision.id)
                                          .limit(bounded + 1)))
    page = rows[:bounded]
    items = []
    for row in page:
        for chunk in legacy_chunks(row.content):
            items.append({**chunk, "kind": "legacy_candidate", "source": {
                "kind": "legacy_revision", "id": row.id, "quote": chunk["content"],
                "position": chunk["position"]},
                "idempotency_key": f"legacy:{row.id}:{chunk['hash']}",
                "original_revision": row.revision, "original_author": row.author})
    next_cursor = _cursor_encode({"as_of": token["as_of"], "time": page[-1].created_at.isoformat(),
                                 "id": page[-1].id}) if len(rows) > bounded and page else None
    return {"items": items, "next_cursor": next_cursor, "as_of": token["as_of"],
            "revision_count": len(page), "preview": True}


async def import_page(user_id: str, project_id: str, *, cursor=None, limit=20, service=None) -> dict:
    """A failed page is replayed using the same revision/content idempotency keys."""
    if service is None:
        from app.agent.memory.structured import structured_memory
        service = structured_memory
    page = await preview_import(user_id, project_id, cursor=cursor, limit=limit)
    results = []
    for item in page["items"]:
        try:
            results.append(await service.submit(user_id, project_id, content=item["content"],
                kind="legacy_candidate", source=item["source"],
                idempotency_key=item["idempotency_key"], base_revision=0))
        except Exception as exc:
            from fastapi import HTTPException
            if not isinstance(exc, HTTPException) or exc.status_code != 409 or "Forgotten memory source is suppressed" not in str(exc.detail):
                raise
            results.append({"status": "suppressed", "source": item["source"], "idempotency_key": item["idempotency_key"]})
    return {"results": results, "next_cursor": page["next_cursor"], "as_of": page["as_of"],
            "revision_count": page["revision_count"], "preview": False}


def merge_suggestions(entries: list[dict], *, threshold=0.84, max_pairs=50) -> list[dict]:
    """Conservative similarity suggestions only; never expire or merge by age."""
    result = []
    for i, left in enumerate(entries):
        for right in entries[i + 1:]:
            if (left.get("user_id"), left.get("project_id"), left.get("scope"), left.get("kind")) != (
                    right.get("user_id"), right.get("project_id"), right.get("scope"), right.get("kind")):
                continue
            normalize = lambda text: re.sub(r"\s+", " ", text.strip()).casefold()
            a, b = normalize(left["content"]), normalize(right["content"])
            score = SequenceMatcher(None, a, b).ratio()
            if a != b and score >= threshold:
                result.append({"entry_ids": [left["id"], right["id"]],
                    "revisions": [left["revision"], right["revision"]],
                    "similarity": round(score, 4), "action": "suggest_merge", "status": "pending"})
                if len(result) >= max_pairs:
                    return result
    return result


async def maintain_memory(user_id: str, project_id: str, *, service=None, limit=100) -> dict:
    """Bounded housekeeping: explicit expiry and reviewable merge suggestions.

    Near-duplicate lexical similarity is deliberately a suggestion, never a
    semantic equivalence assertion. Fixed preferences/decisions have no age TTL.
    Source validation and idempotency remain in the common submission service.
    """
    if service is None:
        from app.agent.memory.structured import structured_memory
        service = structured_memory
    expired = await service.expire_due(user_id, project_id, limit=limit)
    rows = await service.candidates(user_id, project_id)
    current = {row["id"]: row for row in rows}
    suggestions = merge_suggestions(rows, max_pairs=min(50, max(1, limit)))
    submitted = []
    for suggestion in suggestions:
        left, right = [current[identity] for identity in suggestion["entry_ids"]]
        # Project housekeeping does not write global preference suggestions.
        if left.get("project_id") != project_id:
            continue
        identity = json.dumps(sorted(zip(suggestion["entry_ids"], suggestion["revisions"])))
        key = "tidy:" + hashlib.sha256(identity.encode()).hexdigest()
        submitted.append(await service.submit(user_id, project_id, kind="suggestion",
            content=f"建议核对两条近似记忆，确认是否需要合并：\n{left['content']}\n{right['content']}",
            source={"kind": "memory_merge", "entry_ids": suggestion["entry_ids"],
                "revisions": suggestion["revisions"], "excerpt": left["content"] + "\n" + right["content"]},
            base_revision=0, idempotency_key=key))
    return {"expired": expired, "merge_suggestions": submitted, "automatic_semantic_merge": False}


async def process_maintenance(limit=5, *, cadence_seconds=300, service=None) -> int:
    """Leased, durable housekeeping schedule for enabled projects only.

    A reserved internal mutation record supplies a cadence and lease without
    changing the user's mode revision or introducing startup data conversion.
    The mode row is locked only while claiming; no model/network work runs here.
    """
    from sqlalchemy import DateTime, and_, or_, select
    from app.db import session_scope
    from app.models.orm import utcnow
    from app.models.structured_memory import MemoryMutation, MemoryProjectMode
    async with session_scope() as session:
        now = utcnow()
        schedule_key = "maintenance-schedule:" + MemoryProjectMode.project_id
        rows = list((await session.execute(select(MemoryProjectMode, MemoryMutation).outerjoin(
            MemoryMutation, and_(MemoryMutation.user_id == MemoryProjectMode.user_id,
                                 MemoryMutation.idempotency_key == schedule_key))
            .where(MemoryProjectMode.mode.in_(["shadow", "on"]), or_(MemoryMutation.id.is_(None),
                MemoryMutation.result["next_due"].astext.cast(DateTime(timezone=True)) <= now))
            .order_by(MemoryMutation.result["next_due"].astext.asc().nullsfirst(), MemoryProjectMode.project_id)
            .limit(max(1, min(limit, 50))).with_for_update(of=MemoryProjectMode, skip_locked=True))).all())
        claims = []
        for mode, row in rows:
            token = str(uuid4())
            previous = row.result if row else {}
            claim = {"status": "working", "lease_token": token,
                "lease_until": (now + timedelta(minutes=5)).isoformat(),
                "next_due": (now + timedelta(minutes=5)).isoformat(),
                "attempts": previous.get("attempts", 0) + 1}
            if row is None:
                row = MemoryMutation(user_id=mode.user_id,
                    idempotency_key="maintenance-schedule:" + mode.project_id,
                    request_hash="maintenance-schedule-v1", result=claim)
                session.add(row)
            elif row.request_hash != "maintenance-schedule-v1":
                logger.error("Reserved memory maintenance key collision for project %s", mode.project_id)
                continue
            else:
                row.result = claim
            await session.flush()
            claims.append({"id": row.id, "user_id": mode.user_id, "project_id": mode.project_id,
                           "token": token, "attempts": claim["attempts"]})
    for claim in claims:
        error, result = None, None
        try:
            result = await maintain_memory(claim["user_id"], claim["project_id"], service=service)
        except Exception as exc:
            error = type(exc).__name__
            logger.warning("Memory housekeeping for project %s failed: %s", claim["project_id"], error)
        async with session_scope() as session:
            row = await session.get(MemoryMutation, claim["id"], with_for_update=True)
            if row is None or row.result.get("lease_token") != claim["token"]:
                continue
            if datetime.fromisoformat(row.result["lease_until"]) <= utcnow():
                continue
            if error:
                next_due = (utcnow() + timedelta(seconds=min(3600, 30 * 2 ** claim["attempts"]))).isoformat()
                row.result = {"status": "failed" if claim["attempts"] >= 5 else "retry_pending",
                    "attempts": claim["attempts"], "error": error,
                    "next_due": None if claim["attempts"] >= 5 else next_due}
            else:
                row.result = {"status": "applied", "attempts": 0,
                    "next_due": (utcnow() + timedelta(seconds=max(60, cadence_seconds))).isoformat(),
                    "summary": {"expired": result["expired"], "suggestion_count": len(result["merge_suggestions"])}}
    return len(claims)


async def rebuild_index(user_id: str, project_id: str, *, service=None, index=None) -> dict:
    """Requeue current entries; never clear a collection or remove application data."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert
    from app.db import session_scope
    from app.models.structured_memory import MemoryIndexJob
    from app.models.orm import new_id, utcnow
    from app.repositories.memory_updates import require_project
    if service is None:
        from app.agent.memory.structured import structured_memory
        service = structured_memory
    if index is None:
        from app.agent.memory.index import memory_index
        index = memory_index
    async with session_scope() as session:
        await require_project(session, user_id, project_id)
    space = await index.initialize(create=True)
    count = 0
    # Global preferences are separately paginated; they must remain available
    # across projects even if the first project rebuilds a new model space.
    for scope_project in (project_id, None):
        cursor = None
        while True:
            page = await service.list_entries(user_id, scope_project, status="active", cursor=cursor, limit=100)
            ids = [item["id"] for item in page["items"]]
            rows = await service.candidates(user_id, project_id, ids=ids) if ids else []
            async with session_scope() as session:
                for row in rows:
                    now = utcnow()
                    await session.execute(insert(MemoryIndexJob).values(id=new_id(), user_id=user_id,
                        project_id=row.get("project_id"), entry_id=row["id"], revision=row["revision"],
                        operation="upsert", status="pending", attempts=0, next_attempt_at=now,
                        created_at=now, updated_at=now, payload={}).on_conflict_do_update(
                            index_elements=["entry_id", "revision", "operation"],
                            set_={"status": "pending", "attempts": 0, "next_attempt_at": now,
                                  "error": None, "updated_at": now},
                            where=MemoryIndexJob.status != "working"))
                    count += 1
            cursor = page.get("next_cursor")
            if not cursor:
                break
    return {"collection": space.collection, "queued_entries": count, "application_data_deleted": False}
