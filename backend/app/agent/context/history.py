"""Scoped history search/read, immutable projections and resumable index work.

Only public message text and sanitized tool-call parameters are projected.
Provider reasoning, system prompts and credentials are absent. Every lookup joins SQL authority;
vectors and caller-provided references never supply permissions.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import case, delete, func, or_, select

from app.db import session_scope
from app.models.orm import Thread, Run, utcnow
from app.models.context_history import ContextHistorySource as Source, ContextHistoryChunk as Chunk, ContextHistoryJob as Job
from .budget import TokenMeter, stable_json

MAX_RESPONSE_TOKENS = 2000
CHUNK_CHARS = 1800


def digest(content):
    return sha256(content.encode("utf-8")).hexdigest()


def reference(source):
    return f"history-v1:{source.id}:{source.revision}:{source.content_hash}"


def safe_text(content):
    """Project only visible text and redact credential-looking literals."""
    if isinstance(content, list):
        content = "\n".join(item if isinstance(item, str) else str(item.get("text", ""))
            for item in content if isinstance(item, str) or (isinstance(item, dict) and item.get("type") == "text"))
    if not isinstance(content, str):
        content = json.dumps(_public_value(content), ensure_ascii=False)
    else:
        try:
            parsed = json.loads(content)
            cleaned = _public_value(parsed)
            if cleaned != parsed:
                content = json.dumps(cleaned, ensure_ascii=False)
        except (ValueError, TypeError):
            pass
    content = re.sub(r"(?i)\b(?:sk-[a-z0-9_-]{8,}|bearer\s+[a-z0-9._~-]{8,})", "[credential redacted]", content)
    content = re.sub(r'''(?i)(["']?(?:api[_-]?key|password|access[_-]?token|secret|authorization|credential|cookie)["']?\s*[=:]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s,}\n]+)''', r'\1"[redacted]"', content)
    return content


def _public_value(value, depth=0):
    if depth > 16:
        return None
    if isinstance(value, dict):
        return {str(k): _public_value(v, depth + 1) for k, v in value.items()
            if not re.search(r"secret|password|authorization|api.?key|access.?token|credential|cookie|reasoning|thinking|chain.of.thought|system.prompt", str(k), re.I)
            and not str(k).startswith("__")}
    if isinstance(value, list):
        return [_public_value(v, depth + 1) for v in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, (dict, list)):
                cleaned = _public_value(parsed, depth + 1)
                if cleaned != parsed:
                    return json.dumps(cleaned, ensure_ascii=False)
        except (ValueError, TypeError):
            pass
    return value if isinstance(value, (str, int, float, bool)) or value is None else None


def public_message_text(message):
    """Keep public tool-call parameters recoverable without provider metadata."""
    get = message.get if isinstance(message, dict) else lambda key, default=None: getattr(message, key, default)
    content = safe_text(get("content", ""))
    kind = get("type", get("role", ""))
    calls = get("tool_calls", []) if kind in {"ai", "assistant"} else []
    if not isinstance(calls, list) or not calls:
        return content
    public_calls = [{key: _public_value(call[key]) for key in ("id", "name", "args") if key in call}
                    for call in calls if isinstance(call, dict)]
    return safe_text({"content": content, "tool_calls": public_calls})


def encode_cursor(data):
    return base64.urlsafe_b64encode(json.dumps(data, sort_keys=True).encode()).decode().rstrip("=")


def decode_cursor(value):
    try:
        if not isinstance(value, str) or len(value) > 8192:
            raise ValueError()
        result = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except Exception as exc:
        raise ValueError("Invalid context history cursor") from exc


def rrf(*rankings):
    scores = {}
    for ranking in rankings:
        for rank, identifier in enumerate(dict.fromkeys(ranking), 1):
            scores[identifier] = scores.get(identifier, 0) + 1 / (60 + rank)
    return sorted(scores, key=lambda key: (-scores[key], key))


class HistoryService:
    def __init__(self, *, session_factory=None, vector_index=None, token_counter=None):
        self.session_factory = session_factory or session_scope
        self.vector_index = vector_index
        self.meter = TokenMeter(counter=token_counter)

    def _fit_text(self, value, *, remaining):
        """Fit text with the same explicitly configured/estimated Runtime meter."""
        low, high = 0, len(value)
        while low < high:
            middle = (low + high + 1) // 2
            if self.meter.text(stable_json(value[:middle])) <= remaining:
                low = middle
            else:
                high = middle - 1
        return value[:low]

    def _bounded(self, payload, *, texts):
        payload["metering"] = {"estimated": self.meter.counter is None, "limit_tokens": MAX_RESPONSE_TOKENS}
        # Bound the entire serialized response, including references, source
        # positions, coverage and opaque cursors. Preserve every returned hit.
        while self.meter.text(stable_json(payload)) > MAX_RESPONSE_TOKENS:
            candidates = [(owner, field) for owner, field in texts if owner.get(field)]
            if not candidates:
                raise ValueError("History response metadata exceeds read budget")
            owner, field = max(candidates, key=lambda pair: len(pair[0][pair[1]]))
            value = owner[field]
            overflow = self.meter.text(stable_json(payload)) - MAX_RESPONSE_TOKENS
            owner[field] = self._fit_text(value, remaining=max(0, self.meter.text(stable_json(value)) - overflow - 8))
        return payload

    async def _owned(self, session, user_id, thread_id):
        thread = await session.scalar(select(Thread).where(Thread.id == thread_id, Thread.user_id == user_id))
        if thread is None or (thread.metadata_json or {}).get("deleted_at"):
            raise PermissionError("History conversation is unavailable")
        return thread

    async def _governed(self, session, source, thread, *, own_subtask_id=None):
        if ((thread.metadata_json or {}).get("deleted_at") or thread.user_id != source.user_id
                or thread.id != source.thread_id or source.status != "active"):
            return False
        if source.subtask_id:
            authority = await self._subtask_review_authority(session, source.user_id, thread, source.subtask_id)
            source.review_status = authority["review_status"]
            own_pending = bool(own_subtask_id == source.subtask_id and source.review_status == "pending"
                               and authority["lifecycle"] in {"queued", "running"})
            if (source.run_id not in {source.subtask_id, authority["parent_run_id"]}
                    or (source.review_status != "accepted" and not own_pending)):
                return False
        # Forgetting a memory's source must also suppress automatic history recall.
        from app.agent.memory.structured import source_is_suppressed
        if source.subtask_id and await source_is_suppressed(session, source.user_id, thread.project_id,
                "user_run", authority["parent_run_id"], source.content):
            return False
        if await source_is_suppressed(session, source.user_id, thread.project_id,
                "user_run", source.run_id, source.content):
            return False
        if await source_is_suppressed(session, source.user_id, thread.project_id,
                "tool_result" if source.kind == "tool" else "message", source.message_id, source.content):
            return False
        _, _, retired_runs, retired_contents, retired_time = await self._memory_governance(session, source.user_id, thread.project_id)
        if source.run_id in retired_runs:
            return False
        if (source.kind != "user" or source.subtask_id) and (any(content and content in source.content for content in retired_contents)
                or (retired_time and retired_time[0] <= self._aware(source.source_time) <= retired_time[1])):
            # There is no complete dependency graph for old generated answers.
            # Conservative withholding prevents paraphrases restoring a forgotten
            # source; explicit future user inputs remain available.
            return False
        return True

    async def _subtask_review_authority(self, session, user_id, thread, subtask_id):
        """Only a scoped durable task and its real parent may certify a handoff."""
        from app.models.subtask import AgentSubtask
        row = await session.scalar(select(AgentSubtask).join(Run, Run.id == AgentSubtask.parent_run_id).where(
            AgentSubtask.id == subtask_id, AgentSubtask.user_id == user_id,
            AgentSubtask.thread_id == thread.id, AgentSubtask.project_id == thread.project_id,
            Run.user_id == user_id, Run.thread_id == thread.id).execution_options(populate_existing=True))
        if row is None:
            return {"review_status": "blocked", "lifecycle": "missing", "parent_run_id": None}
        review = (row.result or {}).get("review", {})
        status = review.get("status", "pending") if isinstance(review, dict) else "blocked"
        handoff = (row.result or {}).get("handoff", {})
        if row.status == "completed" and status == "accepted" and (not isinstance(handoff, dict) or handoff.get("status") != "needs_input"):
            status = "accepted"
        elif row.status in {"queued", "running", "completed"} and status == "pending":
            status = "pending"
        else:
            status = "blocked"
        return {"review_status": status, "lifecycle": row.status, "parent_run_id": row.parent_run_id}

    async def sync_subtask_review(self, user_id, thread_id, subtask_id):
        """Replayable projection sync; no status is accepted from the caller."""
        async with self.session_factory() as db:
            thread = await self._owned(db, user_id, thread_id)
            authority = await self._subtask_review_authority(db, user_id, thread, subtask_id)
            sources = await db.scalars(select(Source).where(Source.user_id == user_id,
                Source.thread_id == thread_id, Source.subtask_id == subtask_id))
            for source in sources:
                source.review_status = authority["review_status"] if source.run_id in {
                    subtask_id, authority["parent_run_id"]} else "blocked"

    @staticmethod
    def _aware(value):
        return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value

    async def _memory_governance(self, db, user_id, project_id):
        from app.models.structured_memory import MemorySuppression, StructuredMemoryEntry, StructuredMemoryEvidence
        suppressions = list(await db.scalars(select(MemorySuppression).where(MemorySuppression.user_id == user_id,
            MemorySuppression.scope_key.in_(list({project_id or "global", "global"})))))
        entries = list(await db.scalars(select(StructuredMemoryEntry).where(StructuredMemoryEntry.user_id == user_id,
            or_(StructuredMemoryEntry.project_id == project_id, StructuredMemoryEntry.project_id.is_(None)))))
        retired = [entry for entry in entries if entry.status in {"forgotten", "superseded", "expired", "archived"}
                   or (entry.valid_until and self._aware(entry.valid_until) <= utcnow())]
        evidence_ids = {identifier for entry in retired for identifier in entry.evidence_ids}
        evidence = list(await db.scalars(select(StructuredMemoryEvidence).where(StructuredMemoryEvidence.user_id == user_id,
            StructuredMemoryEvidence.id.in_(evidence_ids)))) if evidence_ids else []
        retired_runs = {row.source_id for row in evidence if row.kind in {"user_run", "tool_result", "suggestion"}}
        retired_contents = [entry.content for entry in retired] + [row.excerpt for row in evidence]
        times = [self._aware(row.source_time) for row in evidence]
        return suppressions, entries, retired_runs, retired_contents, (min(times), max(self._aware(e.updated_at) for e in retired)) if times else None

    async def governance_scope(self, user_id, thread_id, messages, *, own_subtask_id=None):
        """Fresh authority fence for raw inputs as well as persisted summaries."""
        from app.agent.memory.structured import source_is_suppressed
        async with self.session_factory() as db:
            thread = await self._owned(db, user_id, thread_id)
            suppressions, entries, retired_runs, retired_contents, retired_time = await self._memory_governance(db, user_id, thread.project_id)
            sources = list(await db.scalars(select(Source).where(Source.user_id == user_id, Source.thread_id == thread_id)))
            reviews = {}
            for source in sources:
                if source.subtask_id:
                    authority = reviews.get(source.subtask_id)
                    if authority is None:
                        authority = await self._subtask_review_authority(db, user_id, thread, source.subtask_id)
                        reviews[source.subtask_id] = authority
                    source.review_status = authority["review_status"] if source.run_id in {
                        source.subtask_id, authority["parent_run_id"]} else "blocked"
            by_message = {}
            for source in sources:
                if source.message_id not in by_message or source.revision > by_message[source.message_id].revision:
                    by_message[source.message_id] = source
            revision = digest(json.dumps({"suppression": sorted((s.id, s.key, s.active) for s in suppressions),
                "entries": sorted((e.id, e.revision, e.status, bool(e.valid_until and self._aware(e.valid_until) <= utcnow()))
                    for e in entries if e.status in {"forgotten", "superseded", "expired", "archived"}
                    or e.superseded_by_id or (e.valid_until and self._aware(e.valid_until) <= utcnow())),
                "sources": sorted((s.id, s.status, s.corrected_by, s.review_status) for s in sources
                                  if s.status != "active" or s.corrected_by or s.subtask_id),
                "subtask_reviews": reviews}, sort_keys=True))
            blocked, ready, refs, corrections = [], [], {}, {}
            blocked_run = False
            for message in messages:
                get = message.get if isinstance(message, dict) else lambda key, default=None: getattr(message, key, default)
                identifier = str(get("id", "") or "")
                if not identifier:
                    continue
                kind = {"human": "user", "ai": "assistant"}.get(get("type", get("role", "")), get("type", get("role", "")))
                extra = get("additional_kwargs", {}) or get("metadata", {}) or {}
                run_id = str(extra.get("run_id") or identifier.rsplit(":", 1)[0])
                content = public_message_text(message)
                source = by_message.get(identifier)
                forbidden = run_id in retired_runs or await source_is_suppressed(db, user_id, thread.project_id, "user_run", run_id, content)
                forbidden |= await source_is_suppressed(db, user_id, thread.project_id, "message", identifier, content)
                if kind == "user":
                    if own_subtask_id:
                        forbidden |= any(value and value in content for value in retired_contents)
                    blocked_run = bool(forbidden)
                elif kind in {"assistant", "tool"}:
                    forbidden |= blocked_run or any(value and value in content for value in retired_contents)
                    run = await db.get(Run, run_id) if run_id else None
                    timestamp = extra.get("created_at") or get("created_at") or (run.created_at if run else None)
                    if timestamp and retired_time:
                        try:
                            moment = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else timestamp
                            forbidden |= retired_time[0] <= self._aware(moment) <= retired_time[1]
                        except (ValueError, TypeError):
                            forbidden = True
                    elif retired_time:
                        forbidden = True  # Unknown dependency/time cannot certify an old answer.
                if source and not await self._governed(db, source, thread, own_subtask_id=own_subtask_id):
                    forbidden = True
                if forbidden:
                    blocked.append(identifier)
                elif source and source.content_hash == digest(content):
                    ready.append(identifier)
                    refs[identifier] = reference(source)
                if source and source.corrected_by:
                    corrections[identifier] = source.corrected_by
            return {"governance_revision": revision, "blocked_message_ids": blocked, "source_refs": refs,
                    "ready_message_ids": ready, "corrections": corrections}

    async def project_messages(self, user_id, thread_id, run_id, messages, *, checkpoint_id=None, complete=True):
        complete = bool(complete and checkpoint_id)
        refs = {}
        eligible = 0
        async with self.session_factory() as db:
            await self._owned(db, user_id, thread_id)
            # Serialize projection with admission/context operations on this thread.
            await db.scalar(select(Thread).where(Thread.id == thread_id).with_for_update())
            for position, message in enumerate(messages):
                get = message.get if isinstance(message, dict) else lambda key, default=None: getattr(message, key, default)
                kind = get("type", get("role", ""))
                kind = {"human": "user", "ai": "assistant"}.get(kind, kind)
                if kind not in {"user", "assistant", "tool"}:
                    continue
                text = public_message_text(message)
                if not text.strip():
                    continue
                identifier = str(get("id", "") or f"{run_id}:position:{position}")
                extra = get("additional_kwargs", {}) or get("metadata", {}) or {}
                source_run = str(extra.get("run_id") or run_id)
                run = await db.get(Run, source_run)
                timestamp = extra.get("created_at") or get("created_at") or (run.created_at if run else None)
                try:
                    timestamp = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else timestamp
                    timestamp = self._aware(timestamp) if timestamp else utcnow()
                except (TypeError, ValueError):
                    timestamp = utcnow()
                content_hash = digest(text)
                eligible += 1
                existing = await db.scalar(select(Source).where(Source.user_id == user_id,
                    Source.thread_id == thread_id, Source.message_id == identifier).order_by(Source.revision.desc()).limit(1))
                if existing and existing.content_hash == content_hash:
                    refs[identifier] = reference(existing)
                    continue
                revision = existing.revision + 1 if existing else 1
                source_id = str(uuid5(NAMESPACE_URL, f"context:{user_id}:{thread_id}:{identifier}:{revision}:{content_hash}"))
                if existing:
                    existing.status, existing.corrected_by = "superseded", source_id
                source = Source(id=source_id, user_id=user_id, thread_id=thread_id, run_id=source_run,
                    subtask_id=extra.get("subtask_id"), message_id=identifier, revision=revision, kind=kind,
                    content=text, content_hash=content_hash, status="active", review_status=str(extra.get("review_status", "not_applicable")),
                    locator={"checkpoint_id": checkpoint_id, "message_id": identifier, "position": position,
                             "tool_call_id": get("tool_call_id"), "redacted": text != get("content", ""),
                             "projection": "public_message_v1", "position_unit": "unicode_codepoints",
                             "message_fields": ["content", "tool_calls"] if get("tool_calls") else ["content"]},
                    source_time=timestamp)
                db.add(source)
                await db.flush()
                for start in range(0, len(text), CHUNK_CHARS):
                    body = text[start:start + CHUNK_CHARS]
                    db.add(Chunk(id=str(uuid5(NAMESPACE_URL, f"{source_id}:{start}")), source_id=source_id,
                        user_id=user_id, thread_id=thread_id, start_offset=start, end_offset=start + len(body),
                        content=body, searchable=body.casefold()))
                db.add(Job(user_id=user_id, thread_id=thread_id, source_id=source_id, operation="index"))
                refs[identifier] = reference(source)
            coverage = await db.scalar(select(Job).where(Job.thread_id == thread_id, Job.operation == "coverage"))
            if coverage is None:
                coverage = Job(user_id=user_id, thread_id=thread_id, operation="coverage", status="complete" if complete else "partial")
                db.add(coverage)
            coverage.status = "complete" if complete else "partial"
            coverage.cursor = {"checkpoint_id": checkpoint_id, "eligible": eligible, "projected": len(refs)}
            coverage.updated_at = utcnow()
        return {"refs": refs, "coverage": {"complete": complete, "eligible": eligible, "projected": len(refs)}}

    async def coverage(self, user_id, thread_id, *, expected_checkpoint_id=None, messages=None):
        async with self.session_factory() as db:
            await self._owned(db, user_id, thread_id)
            job = await db.scalar(select(Job).where(Job.thread_id == thread_id, Job.operation == "coverage"))
            pending = await db.scalar(select(func.count()).select_from(Job).where(Job.thread_id == thread_id,
                Job.operation == "index", Job.status != "complete"))
            current = bool(job and job.status == "complete" and (not expected_checkpoint_id or job.cursor.get("checkpoint_id") == expected_checkpoint_id))
            counts = dict(job.cursor if job else {})
            if messages is not None:
                expected = {}
                for message in messages:
                    get = message.get if isinstance(message, dict) else lambda key, default=None: getattr(message, key, default)
                    if get("type", get("role", "")) not in {"human", "user", "ai", "assistant", "tool"}:
                        continue
                    body = public_message_text(message)
                    if body.strip() and get("id"):
                        expected[str(get("id"))] = digest(body)
                sources = list(await db.scalars(select(Source).where(Source.user_id == user_id, Source.thread_id == thread_id)))
                latest = {}
                for source in sources:
                    if source.message_id not in latest or source.revision > latest[source.message_id].revision:
                        latest[source.message_id] = source
                projected = sum(identifier in latest and latest[identifier].content_hash == checksum for identifier, checksum in expected.items())
                current = current and projected == len(expected)
                counts.update(eligible=len(expected), projected=projected, stale=len(expected) - projected)
            return {"complete": current, "keyword": (job.status if not expected_checkpoint_id or current else "stale") if job else "missing",
                    "semantic_pending": pending, **counts}

    async def search(self, user_id, thread_id, query, *, source_types=None, limit=8, cursor=None, assigned_refs=None):
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            raise ValueError("History query must contain 1–2000 characters")
        if not 1 <= limit <= 8:
            raise ValueError("History search limit must be between 1 and 8")
        kinds = source_types or ["user", "assistant", "tool"]
        if any(kind not in {"user", "assistant", "tool"} for kind in kinds):
            raise ValueError("Unsupported history source type")
        identity = digest(json.dumps([user_id, thread_id, query, kinds, assigned_refs is None, sorted(assigned_refs or [])], ensure_ascii=False))
        offset = 0
        frozen = None
        degraded = None
        if cursor:
            try:
                if not cursor.startswith("hc1:"):
                    raise ValueError()
                cursor_id = str(UUID(cursor[4:]))
            except (ValueError, AttributeError) as exc:
                raise ValueError("Invalid history search cursor") from exc
            async with self.session_factory() as db:
                await self._owned(db, user_id, thread_id)
                stored = await db.get(Job, cursor_id)
                if (stored is None or stored.user_id != user_id or stored.thread_id != thread_id
                        or not stored.operation.startswith("search_")
                        or self._aware(stored.updated_at) < utcnow() - timedelta(days=1)):
                    raise ValueError("History search cursor is unavailable or expired")
                data = stored.cursor
            if data.get("scope") != identity or type(data.get("offset")) is not int or data["offset"] < 0:
                raise ValueError("History cursor scope mismatch")
            offset, frozen = data["offset"], data.get("candidates")
            degraded = data.get("degraded")
            if not isinstance(frozen, list) or len(frozen) > 80 or any(not isinstance(x, str) for x in frozen):
                raise ValueError("Invalid history candidates")
        async with self.session_factory() as db:
            thread = await self._owned(db, user_id, thread_id)
            if frozen is None:
                terms = re.findall(r"[\u3400-\u9fff]+|[\w.+-]+", query.casefold())[:12]
                # Chinese segments and English terms both match substrings. The
                # PostgreSQL trigram index accelerates sufficiently long terms.
                conditions = [Chunk.searchable.contains(term, autoescape=True) for term in terms]
                stmt = select(Chunk).join(Source, Source.id == Chunk.source_id).where(Chunk.user_id == user_id,
                    Chunk.thread_id == thread_id, Source.status == "active", Source.kind.in_(kinds), or_(*conditions))
                keyword = list(await db.scalars(stmt.order_by(Source.source_time.desc(), Chunk.start_offset).limit(40)))
                keyword.sort(key=lambda row: (-sum(row.searchable.count(term) for term in terms), row.id))
                semantic = []
                if self.vector_index:
                    try:
                        semantic = await self.vector_index.search(user_id, thread_id, query, limit=40)
                    except Exception as exc:
                        degraded = f"semantic_unavailable:{type(exc).__name__}"
                else:
                    degraded = "semantic_unavailable"
                frozen = rrf([row.id for row in keyword], semantic)
            hits, used, position = [], 0, offset
            while position < len(frozen) and len(hits) < limit:
                chunk = await db.get(Chunk, frozen[position])
                position += 1
                if not chunk or chunk.user_id != user_id or chunk.thread_id != thread_id:
                    continue
                source = await db.get(Source, chunk.source_id)
                if (source is None or source.kind not in kinds or not await self._governed(db, source, thread)
                        or (assigned_refs is not None and reference(source) not in assigned_refs)):
                    continue
                excerpt = self._fit_text(chunk.content[:600], remaining=max(0, 1400 - used - 360))
                if not excerpt:
                    position -= 1
                    break
                hit = {"reference": reference(source), "kind": source.kind, "message_id": source.message_id,
                    "source_time": source.source_time.isoformat(), "excerpt": excerpt,
                    "start": chunk.start_offset, "end": chunk.start_offset + len(excerpt),
                    "corrected_by": source.corrected_by, "review_status": source.review_status}
                size = self.meter.text(stable_json(hit))
                if used + size > 1500:
                    position -= 1
                    break
                hits.append(hit)
                used += size
        coverage = await self.coverage(user_id, thread_id)
        next_cursor = None
        if position < len(frozen):
            async with self.session_factory() as db:
                await self._owned(db, user_id, thread_id)
                cursor_id = str(uuid4())
                db.add(Job(id=cursor_id, user_id=user_id, thread_id=thread_id, operation="search_" + uuid4().hex[:16],
                    status="complete", cursor={"scope": identity, "offset": position,
                    "candidates": frozen, "degraded": degraded}))
                await db.execute(delete(Job).where(Job.user_id == user_id, Job.thread_id == thread_id,
                    Job.operation.like("search_%"), Job.updated_at < utcnow() - timedelta(days=1)))
                next_cursor = "hc1:" + cursor_id
        payload = {"matches": hits, "next_cursor": next_cursor, "coverage": coverage,
            "degraded": degraded, "reference_data_only": True}
        payload = self._bounded(payload, texts=[(hit, "excerpt") for hit in hits])
        for hit in hits:
            hit["end"] = hit["start"] + len(hit["excerpt"])
        return payload

    async def read(self, user_id, thread_id, reference_value=None, *, reference=None, cursor=None, assigned_refs=None):
        ref = reference_value or reference
        if not isinstance(ref, str) or len(ref) > 300:
            raise ValueError("Invalid history reference")
        pieces = ref.split(":")
        if len(pieces) != 4 or pieces[0] != "history-v1":
            raise ValueError("Invalid history reference")
        offset = 0
        if cursor:
            data = decode_cursor(cursor)
            if data.get("reference") != ref or data.get("owner") != [user_id, thread_id] or type(data.get("offset")) is not int or data["offset"] < 0:
                raise ValueError("History read cursor mismatch")
            offset = data["offset"]
        if assigned_refs is not None and ref not in assigned_refs:
            raise PermissionError("History reference was not assigned to this task")
        async with self.session_factory() as db:
            thread = await self._owned(db, user_id, thread_id)
            source = await db.get(Source, pieces[1])
            if source is None or source.user_id != user_id or source.thread_id != thread_id:
                raise PermissionError("History reference is unavailable")
            if pieces[2:] != [str(source.revision), source.content_hash] or digest(source.content) != source.content_hash:
                raise ValueError("History reference integrity mismatch")
            if not await self._governed(db, source, thread):
                raise PermissionError("History reference is suppressed, superseded or unreviewed")
            if offset > len(source.content):
                raise ValueError("History read offset exceeds source")
            text = self._fit_text(source.content[offset:offset + 1400], remaining=1200)
            end = offset + len(text)
            payload = {"reference": ref, "content": text, "start": offset, "end": end, "sha256": source.content_hash,
                "verified": True, "source_time": source.source_time.isoformat(), "locator": source.locator,
                "corrected_by": source.corrected_by, "reference_data_only": True,
                "next_cursor": encode_cursor({"reference": ref, "owner": [user_id, thread_id], "offset": end}) if end < len(source.content) else None}
            payload = self._bounded(payload, texts=[(payload, "content")])
            # Any final metadata fitting must also adjust original positions.
            payload["end"] = offset + len(payload["content"])
            payload["next_cursor"] = encode_cursor({"reference": ref, "owner": [user_id, thread_id], "offset": payload["end"]}) if payload["end"] < len(source.content) else None
            return payload

    async def invalidate(self, user_id, thread_id, message_ids, *, status="suppressed", corrected_by=None):
        if status not in {"suppressed", "forgotten", "superseded"}:
            raise ValueError("Invalid source governance status")
        async with self.session_factory() as db:
            await self._owned(db, user_id, thread_id)
            rows = list(await db.scalars(select(Source).where(Source.user_id == user_id, Source.thread_id == thread_id,
                Source.message_id.in_(message_ids))))
            for row in rows:
                row.status, row.corrected_by = status, corrected_by
                await self._queue_cleanup(db, user_id, thread_id, source_id=row.id)
            return [reference(row) for row in rows]

    async def _queue_cleanup(self, session, user_id, thread_id, *, source_id=None, reset=False):
        operation = "delete_source" if source_id else "delete_thread"
        existing = await session.scalar(select(Job).where(Job.user_id == user_id,
            Job.thread_id == thread_id, Job.operation == operation, Job.source_id == source_id).with_for_update())
        if existing is None:
            session.add(Job(id=str(uuid5(NAMESPACE_URL, f"history-cleanup:{user_id}:{thread_id}:{source_id or '*'}")),
                user_id=user_id, thread_id=thread_id, source_id=source_id, operation=operation, status="pending",
                cursor={"generation": 0}))
            await session.flush()
        elif reset:
            # A late upsert after a completed cleanup is a new cleanup event.
            existing.status, existing.attempts, existing.error, existing.updated_at = "pending", 0, None, utcnow()
            existing.cursor = {"generation": int((existing.cursor or {}).get("generation", 0)) + 1}

    async def queue_thread_deletion(self, session, user_id, thread_id):
        """Enqueue cleanup inside the caller's tombstone transaction only."""
        thread = await session.scalar(select(Thread).where(Thread.id == thread_id,
            Thread.user_id == user_id).with_for_update())
        if thread is None or not (thread.metadata_json or {}).get("deleted_at"):
            raise PermissionError("History deletion requires an owned conversation tombstone")
        await self._queue_cleanup(session, user_id, thread_id)

    async def backfill(self, user_id, thread_id, reader, *, limit=100, max_pages=10):
        """Explicit maintenance entry point; never runs against the app at import."""
        async with self.session_factory() as db:
            await self._owned(db, user_id, thread_id)
            job = await db.scalar(select(Job).where(Job.thread_id == thread_id, Job.operation == "backfill"))
            if job is None:
                job = Job(user_id=user_id, thread_id=thread_id, operation="backfill", cursor={})
                db.add(job)
                await db.flush()
            cursor, job_id = job.cursor.get("next_cursor"), job.id
            if job.status == "complete":
                return {"complete": True, "pages": 0}
        for page_index in range(max_pages):
            page = await reader.page(thread_id, cursor=cursor, limit=limit)
            await self.project_messages(user_id, thread_id, "history-backfill", page["messages"],
                checkpoint_id=page.get("checkpoint_id"), complete=False)
            cursor = page.get("next_cursor")
            async with self.session_factory() as db:
                job = await db.get(Job, job_id)
                job.cursor, job.updated_at = {"next_cursor": cursor}, utcnow()
                job.status = "pending" if cursor else "complete"
                if not cursor:
                    coverage = await db.scalar(select(Job).where(Job.thread_id == thread_id, Job.operation == "coverage"))
                    coverage.status = "complete"
            if not cursor:
                return {"complete": True, "pages": page_index + 1}
        return {"complete": False, "pages": max_pages, "next_cursor": cursor}

    async def process_index_jobs(self, *, limit=10, user_id=None, thread_id=None):
        if self.vector_index is None:
            return 0
        processed = 0
        # The thread lifecycle fence is SQL. Duplicate vector upserts are safe;
        # immutable source/chunk IDs prevent stale jobs overwriting new revisions.
        async with self.session_factory() as db:
            statement = select(Job).where(Job.operation.in_(["delete_thread", "delete_source", "index"]),
                Job.status != "complete", Job.attempts < 5)
            if user_id is not None:
                statement = statement.where(Job.user_id == user_id)
            if thread_id is not None:
                statement = statement.where(Job.thread_id == thread_id)
            priority = case((Job.operation == "delete_thread", 0), (Job.operation == "delete_source", 1), else_=2)
            jobs = list(await db.scalars(statement.order_by(priority, Job.updated_at).limit(limit)))
            job_ids = [job.id for job in jobs]
        for job_id in job_ids:
            async with self.session_factory() as db:
                job = await db.get(Job, job_id)
                if not job or job.status == "complete":
                    continue
                thread = await db.get(Thread, job.thread_id)
                if thread is None or thread.user_id != job.user_id:
                    job.status = "complete"
                    continue
                operation, owner, conversation, source_id = job.operation, job.user_id, job.thread_id, job.source_id
                generation = int((job.cursor or {}).get("generation", 0))
                source = await db.get(Source, source_id) if source_id else None
                deleted = bool((thread.metadata_json or {}).get("deleted_at"))
                if operation == "index":
                    if deleted:
                        await self._queue_cleanup(db, owner, conversation)
                        job.status, job.updated_at = "complete", utcnow()
                        continue
                    if source is None or not await self._governed(db, source, thread):
                        if source and source.subtask_id and source.status == "active" and source.review_status == "pending":
                            # A pending specialist may become accepted later.
                            # Do not consume attempts or mark its index complete.
                            job.updated_at = utcnow()
                        else:
                            if source:
                                await self._queue_cleanup(db, owner, conversation, source_id=source.id)
                            job.status, job.updated_at = "complete", utcnow()
                        continue
                    chunks = [{key: getattr(c, key) for key in ("id", "content", "user_id", "thread_id", "source_id")}
                        for c in await db.scalars(select(Chunk).where(Chunk.source_id == source.id))]
                elif operation == "delete_thread":
                    if not deleted:
                        job.status, job.error = "complete", "Conversation is not deleted"
                        continue
                    chunks = []
                else:
                    if source is None or source.user_id != owner or source.thread_id != conversation:
                        job.status = "complete"
                        continue
                    chunks = []
                job.attempts += 1
            error = None
            try:
                if operation == "delete_thread":
                    await self.vector_index.delete_thread(owner, conversation)
                elif operation == "delete_source":
                    await self.vector_index.delete_source(owner, conversation, source_id)
                else:
                    for chunk in chunks:
                        await self.vector_index.upsert_chunk(chunk)
            except Exception as exc:
                error = type(exc).__name__
            async with self.session_factory() as db:
                job = await db.get(Job, job_id)
                if job:
                    if operation != "index" and int((job.cursor or {}).get("generation", 0)) != generation:
                        # A late index write re-armed this cleanup while the
                        # old network delete was finishing. Its acknowledgment
                        # cannot erase the newer cleanup request.
                        job.status = "pending"
                    else:
                        job.status, job.error, job.updated_at = ("pending" if error else "complete"), error, utcnow()
                    if operation == "index":
                        # The permission fence may change while embedding or
                        # Qdrant is in flight. Always repair a possible late
                        # write, including after partial network failure.
                        thread = await db.get(Thread, conversation)
                        source = await db.get(Source, source_id)
                        if thread and (thread.metadata_json or {}).get("deleted_at"):
                            await self._queue_cleanup(db, owner, conversation, reset=True)
                        elif thread and source and not await self._governed(db, source, thread):
                            await self._queue_cleanup(db, owner, conversation, source_id=source_id, reset=True)
            processed += not bool(error)
        return processed


from .history_index import HistoryVectorIndex
history_service = HistoryService(vector_index=HistoryVectorIndex())


async def queue_thread_deletion(session, user_id, thread_id):
    """Repository hook; joins its transaction and performs no vector I/O."""
    await history_service.queue_thread_deletion(session, user_id, thread_id)
