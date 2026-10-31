"""Source-checked structured memory. PostgreSQL is the only authority.

Model work happens before these short transactions. An injected session lets a
background worker fence its lease and submit the mutation in one transaction.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import unicodedata
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, text

from app.db import session_scope
from app.models.orm import Run, new_id, utcnow
from app.models.memory_updates import MemoryDocument, MemoryRevision
from app.models.structured_memory import (
    MemoryIndexJob, MemoryMutation, MemoryProjectMode, MemorySourceJob,
    MemorySuppression, StructuredMemoryEntry, StructuredMemoryEvidence,
    StructuredMemoryRevision,
)
from app.repositories.memory_updates import require_project

STATUSES = {"pending", "active", "superseded", "expired", "archived", "forgotten", "rejected"}
KINDS = {"fact", "preference", "decision", "todo", "suggestion", "legacy_candidate"}
MODES = {"off", "shadow", "on"}
logger = logging.getLogger(__name__)
RESERVED_KEYS = ("chapter", "body", "compile", "draft", "version", "formal", "workspace", "章节", "正文", "编译", "正式")


def normalize(content: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", content).split()).casefold()


def content_digest(content: str) -> str:
    return hashlib.sha256(normalize(content).encode("utf-8")).hexdigest()


def request_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def aware(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(422, "Invalid memory time") from exc
    if value.tzinfo is None:
        raise HTTPException(422, "Memory times must include a timezone")
    return value.astimezone(timezone.utc)


def effective(entry: dict, *, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return (entry.get("status") == "active" and not entry.get("superseded_by_id")
            and (not entry.get("valid_from") or aware(entry["valid_from"]) <= now)
            and (not entry.get("valid_until") or aware(entry["valid_until"]) > now))


def correction_allowed(old: dict, *, source_kind: str, source_text: str, content: str,
                       correction_quote: str | None, source_time: datetime,
                       explicit_target: bool) -> bool:
    """Only a precise newer user correction may automatically retire a fact."""
    if not explicit_target or old.get("pinned") or old.get("status") != "active":
        return False
    if source_kind not in {"manual", "user_run"} or source_time < aware(old["source_time"]):
        return False
    # Inspect the complete authoritative source, not only the extractor's
    # selected span: a clipped quotation must not hide an undecided alternative.
    chinese_ambiguity = ("或", "还是", "未决定", "没决定", "尚未决定", "待定", "如果", "可能", "也许", "假设", "是否", "要不要", "可以吗", "不确定", "暂不确定")
    if (any(marker in source_text for marker in chinese_ambiguity)
        or "?" in source_text or "？" in source_text
        or re.search(r"\b(or|either|if|maybe|perhaps|undecided|uncertain|hypothetical|possibly|might|could|whether)\b", source_text, re.IGNORECASE)):
        return False
    if source_kind == "manual":
        return content in source_text
    quote = (correction_quote or "").strip()
    if not quote or quote not in source_text or content not in quote:
        return False
    cues = ("改为", "改成", "更正", "纠正", "不再", "不是", "instead", "correct", "change", "replace")
    identifies_old = old.get("content", "") in quote or (old.get("fact_key") and old["fact_key"] in quote)
    return bool(identifies_old and any(cue in quote.casefold() for cue in cues))


async def memory_lock(session, user_id: str) -> None:
    value = int.from_bytes(hashlib.sha256(("structured-memory:" + user_id).encode()).digest()[:8], "big", signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": value})


async def source_is_suppressed(session, user_id, project_id, kind, source_id, content=None):
    keys = ["origin:" + kind + ":" + source_id]
    if content is not None:
        keys.extend(["source:" + hashlib.sha256(content.encode()).hexdigest(), "content:" + content_digest(content)])
    row = await session.scalar(select(MemorySuppression.id).where(MemorySuppression.user_id == user_id,
        MemorySuppression.scope_key.in_(list({project_id or "global", "global"})), MemorySuppression.active.is_(True),
        MemorySuppression.key.in_(keys)).limit(1))
    return row is not None


@asynccontextmanager
async def transaction(session=None):
    if session is not None:
        yield session
    else:
        async with session_scope() as opened:
            yield opened


def entry_view(row: StructuredMemoryEntry) -> dict:
    fields = ("id", "user_id", "project_id", "scope", "kind", "content", "fact_key", "content_hash", "revision", "status", "pinned",
              "source_time", "valid_from", "valid_until", "supersedes_id", "superseded_by_id", "evidence_ids", "created_at", "updated_at")
    result = {key: getattr(row, key) for key in fields}
    for key, value in list(result.items()):
        if isinstance(value, datetime):
            result[key] = value.isoformat()
    result["metadata"] = row.metadata_json or {}
    if row.status == "active" and row.valid_until and aware(row.valid_until) <= utcnow():
        result["status"] = "expired"
    return result


class StructuredMemoryService:
    async def _owned(self, session, user_id, project_id):
        if project_id is not None:
            await require_project(session, user_id, project_id)

    async def _entry(self, session, user_id, entry_id, *, lock=False):
        query = select(StructuredMemoryEntry).where(StructuredMemoryEntry.id == entry_id, StructuredMemoryEntry.user_id == user_id)
        row = await session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise HTTPException(404, "Memory entry not found")
        await self._owned(session, user_id, row.project_id)
        return row

    async def mode(self, user_id, project_id, *, session=None):
        return (await self.mode_view(user_id, project_id, session=session))["mode"]

    async def mode_view(self, user_id, project_id, *, session=None):
        async with transaction(session) as db:
            await self._owned(db, user_id, project_id)
            row = await db.get(MemoryProjectMode, project_id)
            return {"project_id": project_id, "mode": row.mode if row else "off", "revision": row.revision if row else 0,
                "experiment_group": row.experiment_group if row else None, "experiment_enabled": False}

    async def set_mode(self, user_id, project_id, *, mode, base_revision, idempotency_key, experiment_group=None):
        if mode not in MODES:
            raise HTTPException(422, "Invalid memory mode")
        if experiment_group is not None and (not isinstance(experiment_group, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", experiment_group)):
            raise HTTPException(422, "Invalid reserved experiment group label")
        async with transaction() as db:
            await self._owned(db, user_id, project_id)
            await memory_lock(db, user_id)
            req = request_digest({"project_id": project_id, "mode": mode, "base_revision": base_revision, "experiment_group": experiment_group})
            replay = await self._replay(db, user_id, idempotency_key, req)
            if replay is not None:
                return replay
            row = await db.get(MemoryProjectMode, project_id, with_for_update=True)
            if (row.revision if row else 0) != base_revision:
                raise HTTPException(409, "Memory mode revision changed")
            current = row.mode if row else "off"
            if current == "off" and mode == "on":
                raise HTTPException(409, "Enable shadow mode before turning memory on")
            if row is None:
                row = MemoryProjectMode(project_id=project_id, user_id=user_id, mode=mode, revision=1, experiment_group=experiment_group)
                db.add(row)
            else:
                row.mode, row.revision, row.updated_at = mode, row.revision + 1, utcnow()
                if experiment_group is not None:
                    row.experiment_group = experiment_group
            result = {"project_id": project_id, "mode": mode, "revision": row.revision,
                "experiment_group": row.experiment_group, "experiment_enabled": False}
            await self._record(db, user_id, idempotency_key, req, result)
            return result

    async def _replay(self, session, user_id, key, request_hash):
        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise HTTPException(422, "A memory idempotency key is required")
        if key.startswith("maintenance-schedule:"):
            raise HTTPException(422, "Reserved memory idempotency namespace")
        row = await session.scalar(select(MemoryMutation).where(MemoryMutation.user_id == user_id, MemoryMutation.idempotency_key == key))
        if row:
            if row.request_hash != request_hash:
                raise HTTPException(409, "Idempotency key already used for a different mutation")
            return row.result
        return None

    async def _record(self, session, user_id, key, request_hash, result):
        session.add(MemoryMutation(user_id=user_id, idempotency_key=key, request_hash=request_hash, result=result))

    async def _journal(self, session, row, *, changed=True):
        if changed:
            row.updated_at = utcnow()
        await session.flush()
        snapshot = entry_view(row)
        session.add(StructuredMemoryRevision(entry_id=row.id, revision=row.revision, snapshot=snapshot))
        operation = "upsert" if effective(snapshot) else "delete"
        session.add(MemoryIndexJob(user_id=row.user_id, project_id=row.project_id, entry_id=row.id,
            revision=row.revision, operation=operation, payload=snapshot))
        await session.flush()
        return snapshot

    async def _is_suppressed(self, session, row):
        keys = ["content:" + row.content_hash, "entry:" + row.id]
        evidence = list(await session.scalars(select(StructuredMemoryEvidence).where(
            StructuredMemoryEvidence.id.in_(row.evidence_ids), StructuredMemoryEvidence.user_id == row.user_id)))
        for source in evidence:
            keys.extend(["source:" + source.content_hash, "origin:" + source.kind + ":" + source.source_id])
        return await session.scalar(select(MemorySuppression.id).where(MemorySuppression.user_id == row.user_id,
            MemorySuppression.scope_key == (row.project_id or "global"), MemorySuppression.active.is_(True),
            MemorySuppression.key.in_(keys)).limit(1)) is not None

    async def _source(self, session, user_id, project_id, source, content, key):
        if not isinstance(source, dict):
            raise HTTPException(422, "Memory requires a verifiable source")
        kind = str(source.get("kind") or "")
        now = utcnow()
        locator, source_id, source_time, trusted = {}, "", now, False
        if kind == "manual":
            raw = str(source.get("raw_content") or source.get("excerpt") or content)
            if content not in raw:
                raise HTTPException(422, "Manual memory must quote the supplied input")
            source_id, trusted = "manual:" + key, True
            locator = {"actor": "authenticated_user"}
            if source.get("decision_ref"):
                locator["decision_ref"] = source["decision_ref"]
        elif kind == "user_run":
            source_id = str(source.get("source_id") or source.get("run_id") or "")
            run = await session.get(Run, source_id)
            if run is None or run.user_id != user_id or run.input_json.get("project_id") != project_id:
                logger.warning("memory.source.rejected user=%s project=%s reason=run_ownership", user_id, project_id)
                raise HTTPException(404, "Memory source run not found")
            raw = str(run.input_json.get("goal") or "")
            source_time = aware(run.created_at)
            trusted = content in raw
            locator = {"run_id": run.id, "field": "input_json.goal"}
        elif kind == "legacy_revision":
            document_id, revision = str(source.get("document_id") or ""), source.get("revision")
            if source.get("id"):
                selected = await session.get(MemoryRevision, str(source["id"]))
                if selected is not None:
                    document_id, revision = selected.document_id, selected.revision
            doc = await session.get(MemoryDocument, document_id)
            if doc is None or doc.user_id != user_id or doc.project_id != project_id:
                raise HTTPException(404, "Memory source note not found")
            row = await session.scalar(select(MemoryRevision).where(MemoryRevision.document_id == document_id,
                MemoryRevision.revision == revision, MemoryRevision.status == "committed"))
            if row is None:
                raise HTTPException(404, "Memory source note revision not found")
            source_id, raw, source_time = f"{document_id}:{row.revision}", row.content, aware(row.created_at)
            locator = {"document_id": document_id, "revision": row.revision, "author": row.author}
            position = source.get("position")
            if position is not None:
                if (not isinstance(position, dict) or set(position) != {"start", "end"}
                        or not isinstance(position["start"], int) or not isinstance(position["end"], int)
                        or not 0 <= position["start"] < position["end"] <= len(raw)
                        or raw[position["start"]:position["end"]] != str(source.get("quote") or source.get("excerpt") or content)):
                    raise HTTPException(422, "Historical memory source position is invalid")
                locator["position"] = position
            # Human-owned old notes are historical material, not an automatic
            # assertion that every embedded assistant claim was verified.
        elif kind == "memory_merge":
            ids, revisions = source.get("entry_ids"), source.get("revisions")
            if not isinstance(ids, list) or not isinstance(revisions, list) or len(ids) != 2 or len(revisions) != 2 or len(set(ids)) != 2:
                raise HTTPException(422, "A merge suggestion requires two distinct versioned entries")
            rows = [await self._entry(session, user_id, entry_id, lock=True) for entry_id in ids]
            if any(row.project_id != project_id or row.revision != revision or row.status != "active"
                   for row, revision in zip(rows, revisions)):
                raise HTTPException(409, "Merge suggestion source changed or has a different scope")
            raw = "\n\n".join(row.content for row in rows)
            source_id = "merge:" + request_digest(list(zip(ids, revisions)))
            source_time = max(aware(row.updated_at) for row in rows)
            locator = {"entry_ids": ids, "revisions": revisions}
        elif kind in {"suggestion", "tool_result"}:
            # The only trusted raw context is still an owned run. Tool success
            # and assistant assertions cannot promote memory to business facts.
            source_id = str(source.get("source_id") or source.get("run_id") or "")
            run = await session.get(Run, source_id)
            if run is None or run.user_id != user_id or run.input_json.get("project_id") != project_id:
                raise HTTPException(404, "Memory suggestion source not found")
            raw = str(run.input_json.get("goal") or "")
            source_time = aware(run.created_at)
            locator = {"run_id": run.id, "unverified": True}
        else:
            raise HTTPException(422, "Unregistered memory source kind")
        excerpt = str(source.get("excerpt") or source.get("quote") or content)
        if excerpt not in raw:
            if kind not in {"suggestion", "tool_result", "memory_merge"}:
                logger.warning("memory.source.rejected user=%s project=%s reason=quote_mismatch", user_id, project_id)
                raise HTTPException(422, "Memory source quote does not match original")
            excerpt = raw[:4000]
        source_hash = hashlib.sha256(raw.encode()).hexdigest()
        saved_excerpt = excerpt[:20000]
        excerpt_hash = hashlib.sha256(saved_excerpt.encode()).hexdigest()
        if "position" not in locator and saved_excerpt:
            offset = raw.find(saved_excerpt)
            if offset >= 0:
                locator["position"] = {"start": offset, "end": offset + len(saved_excerpt)}
        scope_key = project_id or "global"
        row = await session.scalar(select(StructuredMemoryEvidence).where(
            StructuredMemoryEvidence.user_id == user_id, StructuredMemoryEvidence.scope_key == scope_key,
            StructuredMemoryEvidence.kind == kind, StructuredMemoryEvidence.source_id == source_id,
            StructuredMemoryEvidence.content_hash == source_hash, StructuredMemoryEvidence.excerpt_hash == excerpt_hash))
        if row is None:
            row = StructuredMemoryEvidence(user_id=user_id, project_id=project_id, scope_key=scope_key,
                kind=kind, source_id=source_id, content_hash=source_hash, excerpt_hash=excerpt_hash,
                excerpt=saved_excerpt, locator=locator,
                source_time=source_time)
            session.add(row)
            await session.flush()
        return row, trusted, raw

    async def submit(self, user_id, project_id, *, content, kind="fact", fact_key="", source,
                     base_revision=0, idempotency_key, scope="project", global_explicit=False,
                     valid_until=None, valid_from=None, target_id=None, correction_quote=None,
                     session=None, **ignored):
        content = str(content).strip()
        if not content or len(content) > 20000 or kind not in KINDS or len(fact_key) > 200:
            raise HTTPException(422, "Invalid memory content or kind")
        if scope not in {"project", "global"} or (scope == "project" and not project_id):
            raise HTTPException(422, "Project memory requires a project")
        if scope == "global" and (kind != "preference" or not global_explicit):
            raise HTTPException(422, "Global memory requires an explicit user preference")
        if fact_key and any(part in fact_key.casefold() for part in RESERVED_KEYS):
            raise HTTPException(422, "Business state must be read from its authoritative record")
        valid_until, valid_from = aware(valid_until), aware(valid_from)
        request = {"operation": "submit", "project_id": project_id, "content": content, "kind": kind,
            "fact_key": fact_key, "source": source, "base_revision": base_revision, "scope": scope,
            "global_explicit": global_explicit, "valid_until": valid_until, "valid_from": valid_from,
            "target_id": target_id, "correction_quote": correction_quote}
        req = request_digest(request)
        async with transaction(session) as db:
            await self._owned(db, user_id, project_id)
            await memory_lock(db, user_id)
            replay = await self._replay(db, user_id, idempotency_key, req)
            if replay is not None:
                return replay
            # An owned project may provide the source for a user explicitly
            # selecting global preference; destination scope stays separate.
            evidence, trusted, raw = await self._source(db, user_id, project_id, source, content, idempotency_key)
            if scope == "global" and evidence.kind != "manual" and not any(marker in raw.casefold() for marker in
                ("所有项目", "全局偏好", "跨项目", "all projects", "global preference")):
                raise HTTPException(422, "Cross-project preference is absent from the source")
            destination = None if scope == "global" else project_id
            scope_key = destination or "global"
            normalized_hash = content_digest(content)
            blocked_keys = ["content:" + normalized_hash, "source:" + evidence.content_hash,
                            "origin:" + evidence.kind + ":" + evidence.source_id]
            suppressed = await db.scalar(select(MemorySuppression.id).where(MemorySuppression.user_id == user_id,
                MemorySuppression.scope_key == scope_key, MemorySuppression.active.is_(True), MemorySuppression.key.in_(blocked_keys)).limit(1))
            if suppressed:
                logger.info("memory.source.suppressed user=%s project=%s source=%s", user_id, project_id, evidence.source_id)
                raise HTTPException(409, "Forgotten memory source is suppressed; explicitly restore before reuse")
            if valid_until and (not trusted or source["kind"] not in {"manual", "user_run"}):
                raise HTTPException(422, "Expiry requires explicit user evidence")
            if valid_until and source["kind"] == "user_run" and valid_until.date().isoformat() not in raw:
                raise HTTPException(422, "Expiry date is absent from the user source")
            old = await self._entry(db, user_id, target_id, lock=True) if target_id else None
            if old and (old.scope != scope or old.project_id != destination):
                raise HTTPException(422, "A correction cannot cross memory scopes")
            if old and old.revision != base_revision:
                raise HTTPException(409, "Memory base revision changed")
            if not old and base_revision != 0:
                raise HTTPException(409, "A new entry requires base_revision zero")
            identical = await db.scalar(select(StructuredMemoryEntry).where(
                StructuredMemoryEntry.user_id == user_id, StructuredMemoryEntry.project_id == destination,
                StructuredMemoryEntry.scope == scope, StructuredMemoryEntry.kind == kind,
                StructuredMemoryEntry.content_hash == normalized_hash,
                StructuredMemoryEntry.status.in_(["active", "pending"])).order_by(StructuredMemoryEntry.created_at).limit(1).with_for_update())
            if identical and (not old or identical.id == old.id):
                if evidence.id not in identical.evidence_ids:
                    identical.evidence_ids = [*identical.evidence_ids, evidence.id]
                    identical.revision += 1
                    result = await self._journal(db, identical)
                else:
                    result = entry_view(identical)
                await self._record(db, user_id, idempotency_key, req, result)
                return result
            conflicts = []
            if old and not fact_key:
                fact_key = old.fact_key
            retired = await db.scalar(select(StructuredMemoryEntry).where(
                StructuredMemoryEntry.user_id == user_id, StructuredMemoryEntry.project_id == destination,
                StructuredMemoryEntry.scope == scope, StructuredMemoryEntry.kind == kind,
                StructuredMemoryEntry.content_hash == normalized_hash,
                StructuredMemoryEntry.status.in_(["superseded", "archived", "rejected", "expired"]))
                .order_by(StructuredMemoryEntry.updated_at.desc()).limit(1).with_for_update())
            # An extractor can omit a fact key, but cannot erase the known
            # lifecycle of an exact old value. A new explicit declaration may
            # be reviewed; an old source must never reactivate that value.
            late_retired_source = bool(retired and aware(evidence.source_time) <= aware(retired.updated_at))
            if retired and not fact_key:
                fact_key = retired.fact_key
            if fact_key:
                conflicts = list(await db.scalars(select(StructuredMemoryEntry).where(
                    StructuredMemoryEntry.user_id == user_id, StructuredMemoryEntry.project_id == destination,
                    StructuredMemoryEntry.scope == scope, StructuredMemoryEntry.fact_key == fact_key,
                    StructuredMemoryEntry.status == "active").with_for_update()))
            approved = bool(old and correction_allowed(entry_view(old), source_kind=evidence.kind,
                source_text=raw, content=content, correction_quote=correction_quote,
                source_time=evidence.source_time, explicit_target=True)
                and (not conflicts or len(conflicts) == 1 and conflicts[0].id == old.id))
            status = "active" if trusted and kind not in {"suggestion", "legacy_candidate"} and not old and not conflicts else "pending"
            if late_retired_source:
                approved = False
                status = "pending"
            if approved:
                status = "active"
            if valid_until and valid_until <= utcnow() and status == "active":
                status = "expired"
            row = StructuredMemoryEntry(id=new_id(), user_id=user_id, project_id=destination, scope=scope,
                kind=kind, content=content, fact_key=fact_key, content_hash=normalized_hash, revision=1,
                status=status, pinned=False, source_time=evidence.source_time, valid_from=valid_from or utcnow(),
                valid_until=valid_until, supersedes_id=old.id if old else None, evidence_ids=[evidence.id],
                metadata_json={"correction_quote": correction_quote, "target_revision": old.revision if old else None,
                    "conflict_ids": [item.id for item in conflicts], "conflict_revisions": {item.id: item.revision for item in conflicts},
                    "source_trusted": trusted, "prior_entry_id": retired.id if retired else None,
                    "late_retired_source": late_retired_source})
            db.add(row)
            if status == "pending" and (old or conflicts):
                logger.info("memory.conflict.pending user=%s project=%s entry=%s targets=%s", user_id, project_id, row.id, len(conflicts))
            if approved:
                old.status, old.superseded_by_id = "superseded", row.id
                old.revision += 1
                await self._journal(db, old)
            result = await self._journal(db, row)
            await self._record(db, user_id, idempotency_key, req, result)
            logger.info("memory.lifecycle user=%s entry=%s action=submit revision=%s", user_id, row.id, row.revision)
            return result

    async def get_entry(self, user_id, entry_id, *, session=None):
        async with transaction(session) as db:
            return entry_view(await self._entry(db, user_id, entry_id))

    async def profile_entry(self, user_id, project_id, *, session=None):
        key = "profile.project" if project_id else "profile.global"
        rows = await self.candidates(user_id, project_id, fact_keys=[key], session=session)
        selected = [row for row in rows if row["project_id"] == project_id and row["kind"] == "preference"]
        if len(selected) > 1:
            raise HTTPException(409, "Resolve conflicting profile memories before editing")
        return selected[0] if selected else None

    async def save_profile(self, user_id, project_id, *, profile, base_revision, base_entry_id,
                           idempotency_key, decision_ref=None):
        """An explicit UI save/decision, with CAS across replacement entry IDs."""
        req = request_digest({"operation": "profile", "project_id": project_id, "profile": profile,
            "base_revision": base_revision, "base_entry_id": base_entry_id, "decision_ref": decision_ref})
        async with transaction() as db:
            await self._owned(db, user_id, project_id)
            await memory_lock(db, user_id)
            replay = await self._replay(db, user_id, idempotency_key, req)
            if replay is not None:
                return replay
            current = await self.profile_entry(user_id, project_id, session=db)
            if (current["id"] if current else None) != base_entry_id or (current["revision"] if current else 0) != base_revision:
                raise HTTPException(409, "Profile memory changed; refresh before saving")
            if profile is None:
                result = {"status": "ignored", "revision": base_revision, "entry_id": base_entry_id}
            else:
                if not isinstance(profile, dict) or set(profile) - {"directions", "methods", "datasets", "constraints"}:
                    raise HTTPException(422, "Unsupported research profile fields")
                for field in ("directions", "methods", "datasets"):
                    if field in profile and (not isinstance(profile[field], list) or len(profile[field]) > 100
                        or any(not isinstance(value, str) or len(value) > 1000 for value in profile[field])):
                        raise HTTPException(422, "Profile lists must contain bounded text")
                if "constraints" in profile and (not isinstance(profile["constraints"], str) or len(profile["constraints"]) > 8000):
                    raise HTTPException(422, "Profile constraints must be bounded text")
                content = json.dumps({"profile": profile}, ensure_ascii=False, sort_keys=True)
                row = await self.submit(user_id, project_id, content=content, kind="preference",
                    fact_key="profile.project" if project_id else "profile.global",
                    scope="project" if project_id else "global", global_explicit=not project_id,
                    source={"kind": "manual", "excerpt": content, "decision_ref": decision_ref},
                    target_id=base_entry_id, base_revision=base_revision,
                    idempotency_key="profile-entry:" + request_digest({"user": user_id, "key": idempotency_key}), session=db)
                result = {"status": "saved" if row["status"] == "active" else "pending_confirmation",
                    "memory_entry": row, "revision": row["revision"], "entry_id": row["id"]}
            await self._record(db, user_id, idempotency_key, req, result)
            return result

    async def expire_due(self, user_id, project_id, *, limit=100):
        async with transaction() as db:
            await self._owned(db, user_id, project_id)
            await memory_lock(db, user_id)
            rows = list(await db.scalars(select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id == user_id,
                StructuredMemoryEntry.project_id == project_id, StructuredMemoryEntry.status == "active",
                StructuredMemoryEntry.valid_until <= utcnow()).limit(min(1000, max(1, limit))).with_for_update()))
            for row in rows:
                row.status, row.revision = "expired", row.revision + 1
                await self._journal(db, row)
            return {"expired": len(rows)}

    async def list_entries(self, user_id, project_id, *, status=None, kind=None, cursor=None, limit=50, include_global=False):
        async with transaction() as db:
            await self._owned(db, user_id, project_id)
            scopes = [StructuredMemoryEntry.project_id == project_id]
            if include_global and project_id is not None:
                scopes.append(and_(StructuredMemoryEntry.project_id.is_(None), StructuredMemoryEntry.scope == "global",
                    StructuredMemoryEntry.kind == "preference"))
            query = select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id == user_id, or_(*scopes))
            if status:
                selected = set(status.split(","))
                if not selected <= STATUSES:
                    raise HTTPException(422, "Invalid memory status")
                conditions = [StructuredMemoryEntry.status.in_(selected - {"expired"})]
                if "expired" in selected:
                    conditions.append(and_(StructuredMemoryEntry.status == "active", StructuredMemoryEntry.valid_until <= utcnow()))
                    conditions.append(StructuredMemoryEntry.status == "expired")
                if selected == {"active"}:
                    query = query.where(StructuredMemoryEntry.valid_from <= utcnow(),
                        or_(StructuredMemoryEntry.valid_until.is_(None), StructuredMemoryEntry.valid_until > utcnow()))
                query = query.where(or_(*conditions))
            if kind:
                if kind not in KINDS:
                    raise HTTPException(422, "Invalid memory kind")
                query = query.where(StructuredMemoryEntry.kind == kind)
            if cursor:
                try:
                    after = base64.urlsafe_b64decode(cursor.encode()).decode()
                except Exception as exc:
                    raise HTTPException(422, "Invalid memory cursor") from exc
                query = query.where(StructuredMemoryEntry.id > after)
            limit = min(200, max(1, limit))
            rows = list(await db.scalars(query.order_by(StructuredMemoryEntry.id).limit(limit + 1)))
            return {"items": [entry_view(row) for row in rows[:limit]],
                "next_cursor": base64.urlsafe_b64encode(rows[limit - 1].id.encode()).decode() if len(rows) > limit else None}

    async def sources(self, user_id, entry_id):
        async with transaction() as db:
            row = await self._entry(db, user_id, entry_id)
            evidence = list(await db.scalars(select(StructuredMemoryEvidence).where(
                StructuredMemoryEvidence.id.in_(row.evidence_ids), StructuredMemoryEvidence.user_id == user_id)))
            revisions = list(await db.scalars(select(StructuredMemoryRevision).where(
                StructuredMemoryRevision.entry_id == row.id).order_by(StructuredMemoryRevision.revision.desc()).limit(200)))
            return {"items": [{"id": item.id, "kind": item.kind, "source_id": item.source_id,
                "content_hash": item.content_hash, "excerpt": item.excerpt, "locator": item.locator,
                "source_time": item.source_time.isoformat()} for item in evidence],
                "revisions": [{"revision": item.revision, "snapshot": item.snapshot, "created_at": item.created_at.isoformat()} for item in revisions]}

    async def candidates(self, user_id, project_id, *, ids=None, fact_keys=None, pinned=False, session=None):
        async with transaction(session) as db:
            await self._owned(db, user_id, project_id)
            now = utcnow()
            query = select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id == user_id,
                or_(and_(StructuredMemoryEntry.scope == "project", StructuredMemoryEntry.project_id == project_id),
                    and_(StructuredMemoryEntry.scope == "global", StructuredMemoryEntry.project_id.is_(None), StructuredMemoryEntry.kind == "preference")),
                StructuredMemoryEntry.status == "active", StructuredMemoryEntry.superseded_by_id.is_(None),
                StructuredMemoryEntry.valid_from <= now,
                or_(StructuredMemoryEntry.valid_until.is_(None), StructuredMemoryEntry.valid_until > now))
            if ids is not None:
                query = query.where(StructuredMemoryEntry.id.in_(list(ids)))
            if fact_keys is not None:
                query = query.where(StructuredMemoryEntry.fact_key.in_(list(fact_keys)))
            if pinned:
                query = query.where(StructuredMemoryEntry.pinned.is_(True))
            query = query.order_by(StructuredMemoryEntry.pinned.desc(), StructuredMemoryEntry.updated_at.desc())
            if not pinned:
                query = query.limit(1000)
            rows = list(await db.scalars(query))
            result = []
            for row in rows:
                if not await self._is_suppressed(db, row):
                    result.append(entry_view(row))
            return result

    async def action(self, user_id, entry_id, action, *, base_revision, idempotency_key, session=None):
        allowed = {"confirm", "reject", "pin", "unpin", "archive", "forget", "restore"}
        if action not in allowed:
            raise HTTPException(422, "Invalid memory action")
        async with transaction(session) as db:
            await memory_lock(db, user_id)
            req = request_digest({"entry_id": entry_id, "action": action, "base_revision": base_revision})
            replay = await self._replay(db, user_id, idempotency_key, req)
            if replay is not None:
                return replay
            row = await self._entry(db, user_id, entry_id, lock=True)
            if row.revision != base_revision:
                raise HTTPException(409, "Memory base revision changed")
            if action == "confirm":
                if row.status != "pending":
                    raise HTTPException(409, "Only pending memories can be confirmed")
                if await self._is_suppressed(db, row):
                    raise HTTPException(409, "This memory source was forgotten; explicitly restore it first")
                # Explicit human confirmation is a new immutable provenance
                # event and may resolve a previously pinned conflict.
                evidence, _, _ = await self._source(db, user_id, row.project_id,
                    {"kind": "manual", "excerpt": row.content}, row.content, idempotency_key)
                row.evidence_ids = [*row.evidence_ids, evidence.id]
                targets = list(dict.fromkeys([*row.metadata_json.get("conflict_ids", []), *([row.supersedes_id] if row.supersedes_id else [])]))
                if len(targets) > 1:
                    raise HTTPException(409, "Resolve ambiguous targets individually before confirmation")
                for target_id in targets:
                    target = await self._entry(db, user_id, target_id, lock=True)
                    if target.project_id != row.project_id or target.scope != row.scope:
                        raise HTTPException(409, "Conflict scope changed")
                    expected = row.metadata_json.get("target_revision") or row.metadata_json.get("conflict_revisions", {}).get(target.id)
                    if expected is not None and target.revision != expected:
                        raise HTTPException(409, "The memory being replaced has changed")
                    if target.status not in {"active", "expired", "archived", "rejected"} or target.superseded_by_id:
                        raise HTTPException(409, "The memory being replaced is no longer active")
                    target.status, target.superseded_by_id = "superseded", row.id
                    target.revision += 1
                    await self._journal(db, target)
                    row.supersedes_id = target.id
                row.status = "expired" if row.valid_until and aware(row.valid_until) <= utcnow() else "active"
            elif action in {"pin", "unpin"}:
                if not effective(entry_view(row)):
                    raise HTTPException(409, "Only active memory may be pinned")
                row.pinned = action == "pin"
            elif action == "restore":
                if row.status not in {"forgotten", "archived", "rejected", "expired"} or row.superseded_by_id:
                    raise HTTPException(409, "This memory cannot be restored")
                if row.valid_until and aware(row.valid_until) <= utcnow():
                    raise HTTPException(409, "Revise the explicit expiry before restoring")
                suppressions = list(await db.scalars(select(MemorySuppression).where(MemorySuppression.user_id == user_id,
                    MemorySuppression.scope_key == (row.project_id or "global"), MemorySuppression.entry_id == row.id).with_for_update()))
                for item in suppressions:
                    item.active = False
                # A restored conflicting value needs a new confirmation.
                conflict = await db.scalar(select(StructuredMemoryEntry.id).where(StructuredMemoryEntry.user_id == user_id,
                    StructuredMemoryEntry.project_id == row.project_id, StructuredMemoryEntry.fact_key == row.fact_key,
                    StructuredMemoryEntry.id != row.id, StructuredMemoryEntry.status == "active").limit(1)) if row.fact_key else None
                row.status = "pending" if conflict else "active"
                if conflict:
                    target = await self._entry(db, user_id, conflict, lock=True)
                    row.metadata_json = {**row.metadata_json, "conflict_ids": [conflict], "conflict_revisions": {conflict: target.revision}}
            elif action == "forget":
                duplicates = list(await db.scalars(select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id == user_id,
                    StructuredMemoryEntry.project_id == row.project_id, StructuredMemoryEntry.content_hash == row.content_hash).with_for_update()))
                keys = {"content:" + row.content_hash}
                for item in duplicates:
                    keys.add("entry:" + item.id)
                    evidence_rows = list(await db.scalars(select(StructuredMemoryEvidence).where(StructuredMemoryEvidence.id.in_(item.evidence_ids))))
                    for source in evidence_rows:
                        keys.update(["source:" + source.content_hash, "origin:" + source.kind + ":" + source.source_id])
                    if item.id != row.id and item.status != "forgotten":
                        item.status, item.pinned, item.revision = "forgotten", False, item.revision + 1
                        await self._journal(db, item)
                for key in keys:
                    existing = await db.scalar(select(MemorySuppression).where(MemorySuppression.user_id == user_id,
                        MemorySuppression.scope_key == (row.project_id or "global"), MemorySuppression.key == key))
                    if existing:
                        existing.active, existing.entry_id = True, row.id
                    else:
                        db.add(MemorySuppression(user_id=user_id, scope_key=row.project_id or "global", key=key, entry_id=row.id))
                row.status, row.pinned = "forgotten", False
            elif action == "reject":
                if row.status != "pending":
                    raise HTTPException(409, "Only pending memory can be rejected")
                row.status = "rejected"
            else:
                if row.status == "forgotten":
                    raise HTTPException(409, "Restore forgotten memory explicitly")
                row.status, row.pinned = "archived", False
            row.revision += 1
            result = await self._journal(db, row)
            await self._record(db, user_id, idempotency_key, req, result)
            return result

    async def retry_source_job(self, user_id, job_id, *, base_revision, idempotency_key):
        async with transaction() as db:
            await memory_lock(db, user_id)
            req = request_digest({"operation": "retry_source", "job_id": job_id, "base_revision": base_revision})
            replay = await self._replay(db, user_id, idempotency_key, req)
            if replay is not None:
                return replay
            row = await db.get(MemorySourceJob, job_id, with_for_update=True)
            if row is None or row.user_id != user_id:
                raise HTTPException(404, "Memory source job not found")
            await self._owned(db, user_id, row.project_id)
            if row.attempts != base_revision:
                raise HTTPException(409, "Memory source job changed")
            if row.status == "working" and row.lease_until and aware(row.lease_until) > utcnow():
                raise HTTPException(409, "Memory extraction is working")
            if row.status != "applied":
                row.status, row.attempts, row.error = "pending", 0, None
                row.lease_token, row.lease_until, row.next_attempt_at, row.updated_at = None, None, utcnow(), utcnow()
            result = {"id": row.id, "status": row.status, "revision": row.attempts}
            await self._record(db, user_id, idempotency_key, req, result)
            return result

    async def status(self, user_id, project_id):
        async with transaction() as db:
            mode = await self.mode(user_id, project_id, session=db)
            async def counts(model):
                scope = model.project_id == project_id
                if model is MemoryIndexJob:
                    scope = or_(scope, model.project_id.is_(None))
                rows = list((await db.execute(select(model.status, func.count()).where(model.user_id == user_id,
                    scope).group_by(model.status))).all())
                data = dict(rows)
                oldest = await db.scalar(select(func.min(model.created_at)).where(model.user_id == user_id,
                    scope, model.status.in_(["pending", "working", "retry_pending"])))
                return {"pending": sum(data.get(key, 0) for key in ("pending", "working", "retry_pending")), "failed": data.get("failed", 0),
                    "oldest_pending_at": oldest.isoformat() if oldest else None,
                    "lag_seconds": round(max(0, (utcnow() - aware(oldest)).total_seconds()), 3) if oldest else 0}
            watermark = await db.scalar(select(func.max(StructuredMemoryEntry.updated_at)).where(
                StructuredMemoryEntry.user_id == user_id, StructuredMemoryEntry.project_id == project_id))
            recent = list(await db.scalars(select(Run).where(Run.user_id == user_id,
                Run.input_json["project_id"].as_string() == project_id).order_by(Run.updated_at.desc()).limit(100)))
            selection = next((row.state_json["memory_selection"] for row in recent
                if isinstance(row.state_json, dict) and isinstance(row.state_json.get("memory_selection"), dict)), {})
            source_jobs = list(await db.scalars(select(MemorySourceJob).where(MemorySourceJob.user_id == user_id,
                MemorySourceJob.project_id == project_id, MemorySourceJob.status != "applied")
                .order_by(MemorySourceJob.created_at, MemorySourceJob.id).limit(20)))
            return {"mode": mode, "extraction": await counts(MemorySourceJob), "index": await counts(MemoryIndexJob),
                "degraded": bool(selection.get("degraded")), "degraded_reason": selection.get("degraded_reason"),
                "constraints_overflow": bool(selection.get("constraints_overflow")),
                "coverage_incomplete": bool(selection.get("coverage_incomplete")),
                "source_jobs": [{"id": row.id, "status": row.status, "attempts": row.attempts,
                    "error": row.error, "source_event_id": row.source_event_id, "updated_at": row.updated_at.isoformat()}
                    for row in source_jobs],
                "last_recall": selection, "watermark": selection.get("watermark") or (watermark.isoformat() if watermark else None)}


structured_memory = StructuredMemoryService()
