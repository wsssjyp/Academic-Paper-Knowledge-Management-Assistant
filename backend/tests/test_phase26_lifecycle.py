"""Offline lifecycle checks using an explicit SQLite SQL-session substitute.

These exercise production statements and transactions but do not establish
PostgreSQL locking, JSONB, migration, or distributed concurrency guarantees.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.agent.memory import structured as mod
from app.models.orm import APP_SCHEMA, Base, Run, utcnow
from app.models.memory_updates import MemoryDocument, MemoryRevision
from app.models.structured_memory import (
    MemoryIndexJob, MemoryMutation, MemorySourceJob, StructuredMemoryEntry,
    StructuredMemoryRevision,
)


@compiles(JSONB, "sqlite")
def _sqlite_jsonb(_type, _compiler, **_kwargs):
    return "JSON"


def _utc(row):
    # SQLite deliberately drops DateTime timezone metadata; normalize only the
    # test adapter. Production rejects naive user timestamps.
    if isinstance(row, datetime) and row.tzinfo is None:
        return row.replace(tzinfo=timezone.utc)
    if row is not None and hasattr(row, "__dict__"):
        for name, value in list(row.__dict__.items()):
            if isinstance(value, datetime) and value.tzinfo is None:
                setattr(row, name, value.replace(tzinfo=timezone.utc))
    return row


class SQLiteAdapter:
    def __init__(self, session):
        self.session = session

    async def get(self, *args, **kwargs):
        return _utc(await self.session.get(*args, **kwargs))

    async def scalar(self, *args, **kwargs):
        return _utc(await self.session.scalar(*args, **kwargs))

    async def scalars(self, *args, **kwargs):
        return [_utc(row) for row in await self.session.scalars(*args, **kwargs)]

    def __getattr__(self, name):
        return getattr(self.session, name)


@pytest_asyncio.fixture
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    names = {"runs", "memory_documents", "memory_revisions", "structured_memory_entries", "structured_memory_evidence",
             "structured_memory_revisions", "memory_suppressions", "memory_mutations", "memory_project_modes", "memory_index_jobs", "memory_source_jobs"}
    async with engine.begin() as connection:
        await connection.execute(text(f"ATTACH DATABASE ':memory:' AS {APP_SCHEMA}"))
        for table in Base.metadata.sorted_tables:
            if table.name in names:
                await connection.run_sync(lambda conn, target=table: target.create(conn))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield SQLiteAdapter(session)
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def owned(_session, user, project):
        if (user, project) not in {("u1", "p1"), ("u1", "p2"), ("u2", "p3")}:
            raise HTTPException(404, "Workspace project not found")

    async def unlocked(_session, _user):
        pass

    monkeypatch.setattr(mod, "session_scope", scope)
    monkeypatch.setattr(mod, "require_project", owned)
    monkeypatch.setattr(mod, "memory_lock", unlocked)
    yield scope
    await engine.dispose()


async def create(content="训练预算两天", *, key="create", **kwargs):
    return await mod.structured_memory.submit("u1", "p1", content=content,
        source={"kind": "manual", "excerpt": content}, idempotency_key=key, **kwargs)


async def run_source(db, goal, *, run_id="r1", user_id="u1", project_id="p1", when=None):
    async with db() as session:
        session.add(Run(id=run_id, thread_id="t1", user_id=user_id, queue_sequence=1,
            input_json={"goal": goal, "project_id": project_id}, created_at=when or utcnow()))
    return {"kind": "user_run", "source_id": run_id, "excerpt": goal}


@pytest.mark.parametrize("old_status,pinned,source_kind,quote,expected", [
    ("active", False, "user_run", "预算两天改为预算一天", True),
    ("active", True, "user_run", "预算两天改为预算一天", False),
    ("active", False, "suggestion", "预算两天改为预算一天", False),
    ("superseded", False, "user_run", "预算两天改为预算一天", False),
    ("active", False, "user_run", "预算一天", False),
    ("active", False, "user_run", "其他预算改为预算一天", False),
])
def test_correction_requires_user_target_and_single_literal_change(old_status, pinned, source_kind, quote, expected):
    old = {"status": old_status, "pinned": pinned, "source_time": "2026-10-01T00:00:00+00:00", "content": "预算两天", "fact_key": "budget"}
    assert mod.correction_allowed(old, source_kind=source_kind, source_text=quote,
        content="预算一天", correction_quote=quote, source_time=datetime(2026, 10, 2, tzinfo=timezone.utc), explicit_target=True) is expected


def test_explicit_timezone_required_and_no_deadline_expiry():
    with pytest.raises(HTTPException):
        mod.aware("2026-10-01T12:00:00")
    assert mod.effective({"status": "active", "kind": "todo", "deadline": "2020-01-01"})
    assert not mod.effective({"status": "active", "valid_until": "2020-01-01T00:00:00+00:00"})


@pytest.mark.asyncio
async def test_create_revision_provenance_and_same_transaction_outbox(db):
    entry = await create(fact_key="training.budget")
    assert entry["status"] == "active" and entry["revision"] == 1
    source = await mod.structured_memory.sources("u1", entry["id"])
    assert source["items"][0]["excerpt"] == entry["content"]
    assert source["items"][0]["content_hash"]
    assert source["revisions"][0]["snapshot"]["evidence_ids"] == entry["evidence_ids"]
    async with db() as session:
        jobs = list(await session.scalars(select(MemoryIndexJob)))
    assert len(jobs) == 1 and jobs[0].operation == "upsert" and jobs[0].revision == 1


@pytest.mark.asyncio
async def test_idempotent_retry_and_conflicting_key(db):
    first = await create()
    assert await create() == first
    with pytest.raises(HTTPException) as conflict:
        await create("其他内容")
    assert conflict.value.status_code == 409
    assert len((await mod.structured_memory.list_entries("u1", "p1"))["items"]) == 1


@pytest.mark.asyncio
async def test_exact_duplicates_merge_evidence_but_do_not_duplicate_entries(db):
    first = await create()
    second = await create("  训练预算两天  ", key="second")
    assert second["id"] == first["id"] and second["revision"] == 2
    assert len(second["evidence_ids"]) == 2
    assert len((await mod.structured_memory.sources("u1", first["id"]))["revisions"]) == 2


@pytest.mark.asyncio
async def test_explicit_newer_correction_retires_old_atomically(db):
    first = await create("预算两天", fact_key="budget")
    source = await run_source(db, "预算两天改为预算一天")
    second = await mod.structured_memory.submit("u1", "p1", content="预算一天", fact_key="budget", source=source,
        target_id=first["id"], base_revision=1, correction_quote=source["excerpt"], idempotency_key="correct")
    old = await mod.structured_memory.get_entry("u1", first["id"])
    assert second["status"] == "active" and old["status"] == "superseded"
    assert old["superseded_by_id"] == second["id"] and second["supersedes_id"] == old["id"]
    assert [entry["id"] for entry in await mod.structured_memory.candidates("u1", "p1")] == [second["id"]]


@pytest.mark.asyncio
async def test_pinned_correction_remains_pending_until_human_confirm(db):
    first = await create("预算两天", fact_key="budget")
    pinned = await mod.structured_memory.action("u1", first["id"], "pin", base_revision=1, idempotency_key="pin")
    second = await create("预算一天", key="correct", fact_key="budget", target_id=first["id"], base_revision=pinned["revision"])
    assert second["status"] == "pending"
    assert (await mod.structured_memory.get_entry("u1", first["id"]))["status"] == "active"
    confirmed = await mod.structured_memory.action("u1", second["id"], "confirm", base_revision=1, idempotency_key="confirm")
    assert confirmed["status"] == "active"
    assert len(confirmed["evidence_ids"]) == 2


@pytest.mark.asyncio
async def test_ambiguous_new_fact_key_and_stale_events_cannot_reactivate(db):
    first = await create("预算两天", fact_key="budget")
    newer = await create("预算一天", key="newer", fact_key="budget", target_id=first["id"], base_revision=1)
    source = await run_source(db, "预算两天", when=utcnow() - timedelta(days=30))
    late = await mod.structured_memory.submit("u1", "p1", content="预算两天", fact_key="budget", source=source, idempotency_key="late")
    assert late["status"] == "pending"
    assert (await mod.structured_memory.get_entry("u1", first["id"]))["status"] == "superseded"
    candidates = await mod.structured_memory.candidates("u1", "p1")
    assert [item["id"] for item in candidates] == [newer["id"]]


@pytest.mark.asyncio
async def test_model_assertions_and_success_receipts_are_only_pending(db):
    source = await run_source(db, "请设计实验")
    for pos, kind in enumerate(("suggestion", "tool_result")):
        item = await mod.structured_memory.submit("u1", "p1", content="实验已完成", source={**source, "kind": kind}, idempotency_key=f"model-{pos}")
        assert item["status"] == "pending"
    assert await mod.structured_memory.candidates("u1", "p1") == []


@pytest.mark.asyncio
async def test_source_forgery_and_cross_owner_project_fail_closed(db):
    source = await run_source(db, "真实原文")
    with pytest.raises(HTTPException) as bad_quote:
        await mod.structured_memory.submit("u1", "p1", content="伪造", source={**source, "excerpt": "不存在的原文"}, idempotency_key="fake")
    assert bad_quote.value.status_code == 422
    for user, project in [("u2", "p1"), ("u1", "p3")]:
        with pytest.raises(HTTPException):
            await mod.structured_memory.submit(user, project, content="真实原文", source=source, idempotency_key="cross")


@pytest.mark.asyncio
async def test_global_only_explicit_preference_and_project_isolation(db):
    await create("项目甲事实", key="p1")
    with pytest.raises(HTTPException):
        await create("全局事实", key="global-bad", scope="global", global_explicit=True)
    global_item = await create("使用中文", key="global", kind="preference", scope="global", global_explicit=True)
    assert global_item["project_id"] is None
    assert [entry["id"] for entry in await mod.structured_memory.candidates("u1", "p2")] == [global_item["id"]]
    assert await mod.structured_memory.candidates("u2", "p3") == []


@pytest.mark.asyncio
async def test_forget_stops_recall_before_index_deletion_and_blocks_old_source(db):
    source = await run_source(db, "训练预算两天")
    first = await mod.structured_memory.submit("u1", "p1", content="训练预算两天", source=source, idempotency_key="r")
    forgotten = await mod.structured_memory.action("u1", first["id"], "forget", base_revision=1, idempotency_key="forget")
    assert forgotten["status"] == "forgotten"
    assert await mod.structured_memory.candidates("u1", "p1", ids=[first["id"]]) == []
    with pytest.raises(HTTPException) as suppressed:
        await mod.structured_memory.submit("u1", "p1", content="训练预算两天", source=source, idempotency_key="retry-old")
    assert suppressed.value.status_code == 409
    async with db() as session:
        assert await mod.source_is_suppressed(session, "u1", "p1", "user_run", "r1", "训练预算两天")
        jobs = list(await session.scalars(select(MemoryIndexJob).where(MemoryIndexJob.operation == "delete")))
    assert len(jobs) == 1
    restored = await mod.structured_memory.action("u1", first["id"], "restore", base_revision=2, idempotency_key="restore")
    assert restored["status"] == "active"
    assert len(await mod.structured_memory.candidates("u1", "p1")) == 1


@pytest.mark.asyncio
async def test_forgotten_shared_source_cannot_confirm_pending_sibling(db):
    source = await run_source(db, "预算两天；另外用中文")
    first = await mod.structured_memory.submit("u1", "p1", content="预算两天", source={**source, "excerpt": "预算两天"}, idempotency_key="first")
    pending = await mod.structured_memory.submit("u1", "p1", content="用中文", kind="suggestion", source={**source, "excerpt": "用中文"}, idempotency_key="sibling")
    await mod.structured_memory.action("u1", first["id"], "forget", base_revision=1, idempotency_key="forget")
    with pytest.raises(HTTPException) as suppressed:
        await mod.structured_memory.action("u1", pending["id"], "confirm", base_revision=1, idempotency_key="confirm")
    assert suppressed.value.status_code == 409


@pytest.mark.asyncio
async def test_global_forget_suppresses_pending_raw_project_source(db):
    source = await run_source(db, "所有项目都使用中文")
    item = await mod.structured_memory.submit("u1", "p1", content="使用中文", kind="preference", scope="global", global_explicit=True,
        source={**source, "excerpt": "使用中文"}, idempotency_key="global")
    await mod.structured_memory.action("u1", item["id"], "forget", base_revision=1, idempotency_key="forget")
    async with db() as session:
        assert await mod.source_is_suppressed(session, "u1", "p1", "user_run", "r1", "所有项目都使用中文")


@pytest.mark.asyncio
async def test_revision_conflict_and_idempotent_action(db):
    first = await create()
    pinned = await mod.structured_memory.action("u1", first["id"], "pin", base_revision=1, idempotency_key="pin")
    assert await mod.structured_memory.action("u1", first["id"], "pin", base_revision=1, idempotency_key="pin") == pinned
    with pytest.raises(HTTPException) as stale:
        await mod.structured_memory.action("u1", first["id"], "archive", base_revision=1, idempotency_key="archive")
    assert stale.value.status_code == 409
    with pytest.raises(HTTPException):
        await mod.structured_memory.get_entry("u2", first["id"])


@pytest.mark.asyncio
async def test_conflict_confirmation_checks_target_revision(db):
    first = await create("预算两天", fact_key="budget")
    pending = await create("预算一天", key="pending", fact_key="budget")
    await mod.structured_memory.action("u1", first["id"], "pin", base_revision=1, idempotency_key="pin")
    with pytest.raises(HTTPException) as conflict:
        await mod.structured_memory.action("u1", pending["id"], "confirm", base_revision=1, idempotency_key="confirm")
    assert conflict.value.status_code == 409


@pytest.mark.asyncio
async def test_only_explicit_expiry_not_age_or_todo_deadline(db):
    expired = await create("限期约束", key="expired", valid_until=utcnow() - timedelta(seconds=1))
    todo = await create("2020年截止任务尚未完成", key="todo", kind="todo")
    assert expired["status"] == "expired"
    assert [item["id"] for item in await mod.structured_memory.candidates("u1", "p1")] == [todo["id"]]
    future = await create("未来生效", key="future", valid_from=utcnow() + timedelta(days=1))
    assert future["id"] not in [item["id"] for item in (await mod.structured_memory.list_entries("u1", "p1", status="active"))["items"]]
    with pytest.raises(HTTPException):
        await mod.structured_memory.action("u1", expired["id"], "restore", base_revision=1, idempotency_key="restore")


@pytest.mark.asyncio
async def test_expire_due_writes_journal_and_delete_job(db):
    entry = await create("会过期", valid_until=utcnow() + timedelta(days=1))
    async with db() as session:
        row = await session.get(StructuredMemoryEntry, entry["id"])
        row.valid_until = utcnow() - timedelta(seconds=1)
    assert await mod.structured_memory.expire_due("u1", "p1") == {"expired": 1}
    assert (await mod.structured_memory.get_entry("u1", entry["id"]))["revision"] == 2


@pytest.mark.asyncio
async def test_historical_import_remains_pending_idempotent_and_preserves_original(db):
    async with db() as session:
        session.add(MemoryDocument(id="doc", user_id="u1", project_id="p1", path="/memories/p1", revision=1))
        session.add(MemoryRevision(id="legacy", document_id="doc", revision=1, content="助手推测：实验已完成", content_hash="hash",
            sections={}, author="agent", sources={}, status="committed"))
    params = dict(content="助手推测：实验已完成", kind="legacy_candidate", source={"kind": "legacy_revision", "id": "legacy", "quote": "助手推测：实验已完成"}, idempotency_key="import")
    item = await mod.structured_memory.submit("u1", "p1", **params)
    assert item["status"] == "pending"
    assert await mod.structured_memory.submit("u1", "p1", **params) == item
    async with db() as session:
        assert (await session.get(MemoryRevision, "legacy")).content == "助手推测：实验已完成"


@pytest.mark.asyncio
async def test_mode_rollout_is_revisioned_and_staged(db):
    service = mod.structured_memory
    assert await service.mode("u1", "p1") == "off"
    with pytest.raises(HTTPException):
        await service.set_mode("u1", "p1", mode="on", base_revision=0, idempotency_key="bad")
    shadow = await service.set_mode("u1", "p1", mode="shadow", base_revision=0, idempotency_key="shadow")
    assert shadow["revision"] == 1
    assert (await service.set_mode("u1", "p1", mode="on", base_revision=1, idempotency_key="on"))["revision"] == 2
    assert await service.mode("u1", "p1") == "on"


@pytest.mark.asyncio
async def test_source_retry_revision_ownership_and_idempotency(db):
    async with db() as session:
        session.add(MemorySourceJob(id="job", user_id="u1", project_id="p1", source_event_id="event", status="failed", attempts=5))
    result = await mod.structured_memory.retry_source_job("u1", "job", base_revision=5, idempotency_key="retry")
    assert result["status"] == "pending"
    assert await mod.structured_memory.retry_source_job("u1", "job", base_revision=5, idempotency_key="retry") == result
    with pytest.raises(HTTPException):
        await mod.structured_memory.retry_source_job("u2", "job", base_revision=0, idempotency_key="cross")


@pytest.mark.asyncio
async def test_reserved_business_facts_and_nonexistent_source_rejected(db):
    with pytest.raises(HTTPException):
        await create("正文已接受", fact_key="workspace.formal.accepted")
    with pytest.raises(HTTPException):
        await mod.structured_memory.submit("u1", "p1", content="已编译", source={"kind": "user_run", "source_id": "missing"}, idempotency_key="missing")


@pytest.mark.asyncio
async def test_external_transaction_rolls_back_entry_revision_and_outbox_together(db):
    with pytest.raises(RuntimeError):
        async with db() as session:
            await mod.structured_memory.submit("u1", "p1", content="会回滚", source={"kind": "manual", "excerpt": "会回滚"},
                idempotency_key="rollback", session=session)
            raise RuntimeError("fenced worker transaction aborted")
    async with db() as session:
        assert list(await session.scalars(select(StructuredMemoryEntry))) == []
        assert list(await session.scalars(select(StructuredMemoryRevision))) == []
        assert list(await session.scalars(select(MemoryIndexJob))) == []
        assert list(await session.scalars(select(MemoryMutation))) == []


@pytest.mark.asyncio
async def test_memory_merge_evidence_is_versioned_pending_and_scope_checked(db):
    first = await create("预算至多两天", key="first")
    second = await create("预算最多两天", key="second")
    source = {"kind": "memory_merge", "entry_ids": [first["id"], second["id"]], "revisions": [1, 1]}
    merged = await mod.structured_memory.submit("u1", "p1", content="建议合并预算约束", kind="suggestion", source=source, idempotency_key="merge")
    assert merged["status"] == "pending"
    evidence = (await mod.structured_memory.sources("u1", merged["id"]))["items"][0]
    assert evidence["locator"]["entry_ids"] == source["entry_ids"]
    await mod.structured_memory.action("u1", first["id"], "pin", base_revision=1, idempotency_key="pin")
    with pytest.raises(HTTPException):
        await mod.structured_memory.submit("u1", "p1", content="建议合并", source=source, idempotency_key="stale")


@pytest.mark.asyncio
async def test_profile_whole_document_cas_includes_replacement_id(db):
    service = mod.structured_memory
    initial = await service.save_profile("u1", "p1", profile={"directions": ["RAG"]}, base_revision=0,
        base_entry_id=None, idempotency_key="profile-1")
    second = await service.save_profile("u1", "p1", profile={"directions": ["Vision"]}, base_revision=initial["revision"],
        base_entry_id=initial["entry_id"], idempotency_key="profile-2")
    assert second["entry_id"] != initial["entry_id"] and second["revision"] == 1
    with pytest.raises(HTTPException) as stale:
        await service.save_profile("u1", "p1", profile={"directions": ["Stale"]}, base_revision=1,
            base_entry_id=initial["entry_id"], idempotency_key="profile-stale")
    assert stale.value.status_code == 409
    assert await service.save_profile("u1", "p1", profile={"directions": ["Vision"]}, base_revision=initial["revision"],
        base_entry_id=initial["entry_id"], idempotency_key="profile-2") == second


@pytest_asyncio.fixture
async def profile_client(db, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from fastapi import FastAPI
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from langgraph.store.memory import InMemoryStore
    from app.api import profile
    from app.auth import get_current_user
    from app.db import get_session
    from app.agent.memory.service import MemoryService
    app = FastAPI()
    app.include_router(profile.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="u1")

    async def route_session():
        async with db() as session:
            yield session

    async def checked(_session, _user, thread_id, *, required=False):
        if required and not thread_id:
            raise HTTPException(422, "Thread required")
        if thread_id and thread_id != "t1":
            raise HTTPException(404, "Thread not found")
        return thread_id or ""

    app.dependency_overrides[get_session] = route_session
    legacy = MemoryService(InMemoryStore())
    monkeypatch.setattr(profile, "_memory_service", AsyncMock(return_value=legacy))
    monkeypatch.setattr(profile, "_thread_scope", checked)
    monkeypatch.setattr(profile, "_authority_context", AsyncMock(side_effect=lambda session, user, thread: ("p1" if thread else None, "on")))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, legacy


@pytest.mark.asyncio
async def test_governed_profile_api_requires_cas_and_keeps_legacy_separate(profile_client):
    client, legacy = profile_client
    await legacy.save_profile(user_id="u1", thread_id="", scope="global", profile={"directions": ["Old"]})
    response = await client.get("/api/v2/profile")
    assert response.json()["global_profile"] == {}
    assert response.json()["legacy_global_profile"]["directions"] == ["Old"]
    assert (await client.put("/api/v2/profile", json={"scope": "global", "profile": {"directions": ["New"]}})).status_code == 422
    body = {"scope": "global", "profile": {"directions": ["New"]}, "base_revision": 0, "base_entry_id": None, "idempotency_key": "profile-save"}
    response = await client.put("/api/v2/profile", json=body)
    assert response.status_code == 200 and response.json()["status"] == "saved"
    saved = (await client.get("/api/v2/profile")).json()
    assert saved["global_profile"]["directions"] == ["New"]
    assert saved["memory_meta"]["global"]["revision"] == 1
    assert (await legacy.load("u1", ""))["global_profile"]["directions"] == ["Old"]


@pytest.mark.asyncio
async def test_governed_project_profile_apply_uses_saved_suggestion_and_cas(profile_client):
    client, legacy = profile_client
    suggestions = await legacy.save_suggestions(user_id="u1", thread_id="t1", suggestions=[{"field": "directions", "value": ["RAG"], "reason": "model proposal"}])
    sid = suggestions[0]["id"]
    response = await client.post(f"/api/v2/profile/suggestions/{sid}/apply", json={"thread_id": "t1", "base_revision": 0,
        "base_entry_id": None, "idempotency_key": "apply"})
    assert response.status_code == 200 and response.json()["status"] == "applied"
    loaded = (await client.get("/api/v2/profile?thread_id=t1")).json()
    assert loaded["thread_profile"]["directions"] == ["RAG"]
    assert await legacy.list_suggestions("u1", "t1") == []
    evidence = await mod.structured_memory.sources("u1", response.json()["entry_id"])
    assert evidence["items"][0]["locator"]["decision_ref"]["suggestion_id"] == sid


@pytest.mark.asyncio
async def test_profile_suggestion_cannot_silently_promote_global(profile_client):
    client, legacy = profile_client
    sid = (await legacy.save_suggestions(user_id="u1", thread_id="t1", scope="global",
        suggestions=[{"field": "constraints", "value": "model global claim"}]))[0]["id"]
    response = await client.post(f"/api/v2/profile/suggestions/{sid}/apply", json={"thread_id": "t1", "base_revision": 0,
        "base_entry_id": None, "idempotency_key": "apply-global"})
    assert response.status_code == 422
    assert await mod.structured_memory.profile_entry("u1", None) is None


@pytest.mark.asyncio
async def test_structured_api_rejects_identity_spoof_and_preserves_edit_cas(db):
    from httpx import ASGITransport, AsyncClient
    from fastapi import FastAPI
    from types import SimpleNamespace
    from app.api import memory_entries
    from app.auth import get_current_user
    app = FastAPI()
    app.include_router(memory_entries.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="u1")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        payload = {"project_id": "p1", "content": "中文回答", "base_revision": 0, "idempotency_key": "ui"}
        assert (await client.post("/api/v2/memory/entries", json={**payload, "user_id": "u2"})).status_code == 422
        created = await client.post("/api/v2/memory/entries", json=payload)
        assert created.status_code == 200
        entry_id = created.json()["id"]
        response = await client.patch(f"/api/v2/memory/entries/{entry_id}", json={"content": "英文回答", "base_revision": 0, "idempotency_key": "bad-edit"})
        assert response.status_code == 409
        response = await client.get(f"/api/v2/memory/entries/{entry_id}/sources")
        assert response.json()["items"][0]["excerpt"] == "中文回答"


@pytest.mark.asyncio
async def test_project_list_option_includes_only_owned_explicit_globals(db):
    project_item = await create("本项目事实", key="local")
    global_item = await create("跨项目中文偏好", key="global", kind="preference", scope="global", global_explicit=True)
    await mod.structured_memory.submit("u2", "p3", content="另一个用户的全局偏好", kind="preference", scope="global", global_explicit=True,
        source={"kind": "manual"}, idempotency_key="other-global")
    service = mod.structured_memory
    assert [item["id"] for item in (await service.list_entries("u1", "p1"))["items"]] == [project_item["id"]]
    items = (await service.list_entries("u1", "p1", include_global=True))["items"]
    assert {item["id"] for item in items} == {project_item["id"], global_item["id"]}
    assert [item["id"] for item in (await service.list_entries("u1", None))["items"]] == [global_item["id"]]
    with pytest.raises(HTTPException):
        await service.list_entries("u2", "p1", include_global=True)


@pytest.mark.asyncio
async def test_mode_experiment_label_is_reserved_not_enabled(db):
    service = mod.structured_memory
    result = await service.set_mode("u1", "p1", mode="shadow", base_revision=0, idempotency_key="mode", experiment_group="future-cohort")
    assert result["experiment_group"] == "future-cohort" and result["experiment_enabled"] is False
    assert (await service.mode_view("u1", "p1"))["experiment_group"] == "future-cohort"
    with pytest.raises(HTTPException):
        await create(key="maintenance-schedule:p1")


@pytest.mark.asyncio
async def test_status_uses_owned_run_audit_and_pending_age(db):
    await run_source(db, "研究请求")
    async with db() as session:
        row = await session.get(Run, "r1")
        row.state_json = {"memory_selection": {"degraded": True, "degraded_reason": "TimeoutError", "coverage_incomplete": True,
            "constraints_overflow": False, "watermark": "source:1"}}
        session.add(MemorySourceJob(id="pending", user_id="u1", project_id="p1", source_event_id="source:1", status="pending", attempts=0,
            created_at=utcnow() - timedelta(minutes=2)))
    status = await mod.structured_memory.status("u1", "p1")
    assert status["degraded"] and status["coverage_incomplete"] and status["degraded_reason"] == "TimeoutError"
    assert status["watermark"] == "source:1" and status["extraction"]["pending"] == 1
    assert status["extraction"]["lag_seconds"] >= 119


@pytest.mark.asyncio
async def test_keyless_old_source_cannot_reactivate_superseded_content(db):
    source = await run_source(db, "预算两天", when=utcnow() - timedelta(days=1))
    first = await mod.structured_memory.submit("u1", "p1", content="预算两天", fact_key="budget", source=source, idempotency_key="old")
    current = await create("预算一天", key="new", fact_key="budget", target_id=first["id"], base_revision=1)
    late = await mod.structured_memory.submit("u1", "p1", content="预算两天", source=source, idempotency_key="late-keyless")
    assert late["status"] == "pending" and late["fact_key"] == "budget"
    assert late["metadata"]["prior_entry_id"] == first["id"] and late["metadata"]["late_retired_source"]
    assert [item["id"] for item in await mod.structured_memory.candidates("u1", "p1")] == [current["id"]]


@pytest.mark.parametrize("source_text,quote", [
    ("预算两天改为预算一天或预算三天，尚未决定", "预算两天改为预算一天"),
    ("预算两天改为预算一天？", "预算两天改为预算一天"),
    ("如果可以，预算两天改为预算一天", "预算两天改为预算一天"),
    ("change budget from two to one or three; undecided", "change budget from two to one"),
])
def test_ambiguous_source_cannot_be_hidden_by_trimmed_correction_quote(source_text, quote):
    english = source_text.startswith("change")
    old = {"status": "active", "pinned": False, "source_time": "2026-10-01T00:00:00+00:00", "content": "two" if english else "预算两天", "fact_key": "budget"}
    assert not mod.correction_allowed(old, source_kind="user_run", source_text=source_text,
        content="one" if english else "预算一天", correction_quote=quote, source_time=utcnow(), explicit_target=True)


@pytest.mark.asyncio
async def test_ambiguous_correction_keeps_old_active_and_new_pending(db):
    first = await create("预算两天", fact_key="budget")
    source = await run_source(db, "预算两天改为预算一天或预算三天，尚未决定")
    new = await mod.structured_memory.submit("u1", "p1", content="预算一天", fact_key="budget", source=source,
        target_id=first["id"], base_revision=1, correction_quote="预算两天改为预算一天", idempotency_key="ambiguous")
    assert new["status"] == "pending"
    assert (await mod.structured_memory.get_entry("u1", first["id"]))["status"] == "active"
    assert [item["id"] for item in await mod.structured_memory.candidates("u1", "p1")] == [first["id"]]


@pytest.mark.asyncio
async def test_status_includes_global_owned_index_tasks_and_bounded_source_diagnostics(db):
    await create("全局中文", key="global", kind="preference", scope="global", global_explicit=True)
    async with db() as session:
        for index in range(25):
            session.add(MemorySourceJob(id=f"job-{index:02}", user_id="u1", project_id="p1", source_event_id=f"event-{index:02}",
                status="failed", attempts=5, error="offline failure", created_at=utcnow() + timedelta(seconds=index)))
        session.add(MemorySourceJob(id="other-job", user_id="u2", project_id="p3", source_event_id="other-event", status="failed", attempts=5))
    status = await mod.structured_memory.status("u1", "p1")
    assert status["index"]["pending"] == 1
    assert status["extraction"]["failed"] == 25
    assert len(status["source_jobs"]) == 20
    assert status["source_jobs"][0]["id"] == "job-00" and status["source_jobs"][-1]["id"] == "job-19"
    assert all(job["attempts"] == 5 and job["error"] == "offline failure" for job in status["source_jobs"])


@pytest.mark.asyncio
async def test_distinct_facts_in_one_source_retain_their_own_exact_quotes_and_positions(db):
    source = await run_source(db, "预算两天；使用中文")
    budget = await mod.structured_memory.submit("u1", "p1", content="预算两天", source={**source, "excerpt": "预算两天"}, idempotency_key="budget")
    language = await mod.structured_memory.submit("u1", "p1", content="使用中文", source={**source, "excerpt": "使用中文"}, idempotency_key="language")
    left = (await mod.structured_memory.sources("u1", budget["id"]))["items"][0]
    right = (await mod.structured_memory.sources("u1", language["id"]))["items"][0]
    assert left["id"] != right["id"] and left["content_hash"] == right["content_hash"]
    assert left["excerpt"] == "预算两天" and right["excerpt"] == "使用中文"
    assert left["locator"]["position"] == {"start": 0, "end": 4}
    assert right["locator"]["position"] == {"start": 5, "end": 9}
