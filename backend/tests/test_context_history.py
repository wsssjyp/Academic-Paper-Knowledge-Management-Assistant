"""Offline SQL authority tests. SQLite is explicit; no real deployment is touched."""
from contextlib import asynccontextmanager
from datetime import timedelta
import json

import pytest
import pytest_asyncio
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.agent.context.history import HistoryService, digest, rrf, safe_text
from app.models.context_history import ContextHistorySource as Source, ContextHistoryChunk as Chunk, ContextHistoryJob as Job
from app.models.orm import APP_SCHEMA, Artifact, Base, Run, Thread, utcnow
from app.models.structured_memory import MemorySuppression, StructuredMemoryEntry, StructuredMemoryEvidence
from app.models.subtask import AgentSubtask


@compiles(JSONB, "sqlite")
def _sqlite_jsonb(_type, _compiler, **_kwargs):
    return "JSON"


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    wanted = {"threads", "runs", "artifacts", "context_history_sources", "context_history_chunks", "context_history_jobs",
              "memory_suppressions", "structured_memory_entries", "structured_memory_evidence", "agent_subtasks"}
    async with engine.begin() as connection:
        await connection.execute(text(f"ATTACH DATABASE ':memory:' AS {APP_SCHEMA}"))
        for table in Base.metadata.sorted_tables:
            if table.name in wanted:
                await connection.run_sync(lambda conn, target=table: target.create(conn))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def scope():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async with scope() as session:
        session.add_all([Thread(id="t1", user_id="u1", project_id="p1"), Thread(id="t2", user_id="u2", project_id="p2"),
                         Thread(id="t3", user_id="u1", project_id="p1")])
        session.add_all([Run(id="r1", user_id="u1", thread_id="t1", queue_sequence=1),
                         Run(id="r2", user_id="u2", thread_id="t2", queue_sequence=1)])
        session.add_all([AgentSubtask(id=identifier, parent_run_id="r1", user_id="u1", project_id="p1", thread_id="t1",
            tool_call_id="dispatch:" + identifier, status="running", checkpoint_ns="subagent:" + identifier,
            output_dir="/tasks/" + identifier, deadline=utcnow() + timedelta(hours=1)) for identifier in ("child-a", "child-b")])
    yield scope
    await engine.dispose()


async def project(service, content="训练预算48小时，使用QLoRA，batch_size=16", **extra):
    return await service.project_messages("u1", "t1", "r1", [HumanMessage(id="m1", content=content,
        additional_kwargs={"run_id": "r1", **extra})], checkpoint_id="controlled-checkpoint")


@pytest.mark.asyncio
async def test_late_checkpoint_message_reports_incomplete_keyword_coverage(db):
    service = HistoryService(session_factory=db)
    content = "original saved message"
    await project(service, content)
    original = HumanMessage(id="m1", content=content)
    assert (await service.coverage("u1", "t1", messages=[original]))["complete"] is True
    late = AIMessage(id="late-delivery", content="late checkpoint delivery")
    coverage = await service.coverage("u1", "t1", messages=[original, late])
    assert coverage["complete"] is False and coverage["projected"] == 1 and coverage["stale"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["训练预算", "48", "48小时", "QLoRA", "qlora", "batch_size", "16", "使用", "预算", "训练", "batch_size=16", "48 16"])
async def test_chinese_english_exact_numbers_keyword_search(db, query):
    service = HistoryService(session_factory=db)
    result = await project(service)
    found = await service.search("u1", "t1", query)
    assert found["matches"][0]["reference"] == result["refs"]["m1"]
    assert found["coverage"]["complete"]
    assert found["degraded"] == "semantic_unavailable"


@pytest.mark.asyncio
async def test_full_source_pagination_is_exact_and_verified(db):
    service = HistoryService(session_factory=db)
    content = "精确数字0.1234以及English术语\n" * 400
    result = await project(service, content)
    cursor, pages = None, []
    while True:
        page = await service.read("u1", "t1", result["refs"]["m1"], cursor=cursor)
        assert page["verified"] and page["sha256"] == digest(content)
        assert len(json.dumps(page, ensure_ascii=False)) < 2500
        pages.append(page["content"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert "".join(pages) == content


@pytest.mark.asyncio
@pytest.mark.parametrize("user,thread", [("u2", "t1"), ("u1", "t2"), ("u1", "missing")])
async def test_cross_user_thread_denied(db, user, thread):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    with pytest.raises(PermissionError):
        await service.read(user, thread, ref)
    with pytest.raises(PermissionError):
        await service.search(user, thread, "48")


@pytest.mark.asyncio
async def test_same_user_other_thread_reference_denied(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t3", ref)


@pytest.mark.asyncio
async def test_child_can_only_use_assigned_references(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    assert not (await service.search("u1", "t1", "48", assigned_refs=[]))["matches"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref, assigned_refs=[])
    assert (await service.read("u1", "t1", ref, assigned_refs=[ref]))["content"]


@pytest.mark.asyncio
async def test_projection_idempotency_and_revision_integrity(db):
    service = HistoryService(session_factory=db)
    first = await project(service)
    second = await project(service)
    assert first == second
    changed = await project(service, "预算更正为72小时")
    assert changed["refs"] != first["refs"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", first["refs"]["m1"])
    assert (await service.read("u1", "t1", changed["refs"]["m1"]))["content"] == "预算更正为72小时"
    async with db() as session:
        sources = list(await session.scalars(select(Source)))
        assert len(sources) == 2
        assert sum(row.status == "active" for row in sources) == 1


@pytest.mark.asyncio
async def test_tombstone_blocks_search_read_projection_immediately(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    async with db() as session:
        thread = await session.get(Thread, "t1")
        thread.metadata_json = {"deleted_at": utcnow().isoformat()}
    for operation in (service.search("u1", "t1", "48"), service.read("u1", "t1", ref), project(service)):
        with pytest.raises(PermissionError):
            await operation


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["forgotten", "superseded", "suppressed"])
async def test_invalidated_source_cannot_resurface(db, status):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    await service.invalidate("u1", "t1", ["m1"], status=status, corrected_by="new-source")
    assert not (await service.search("u1", "t1", "48"))["matches"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)
    await project(service)
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)


@pytest.mark.asyncio
async def test_memory_suppression_checks_actual_user_run_origin(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service))["refs"]["m1"]
    async with db() as session:
        session.add(MemorySuppression(user_id="u1", scope_key="p1", key="origin:user_run:r1", entry_id="forgotten"))
    assert not (await service.search("u1", "t1", "48"))["matches"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)
    governed = await service.governance_scope("u1", "t1", [HumanMessage(id="m1", content="训练预算48小时", additional_kwargs={"run_id": "r1"}),
        AIMessage(id="a1", content="48小时训练", additional_kwargs={"run_id": "r1"})])
    assert governed["blocked_message_ids"] == ["m1", "a1"]


@pytest.mark.asyncio
async def test_governance_revision_stable_on_ordinary_new_projections(db):
    service = HistoryService(session_factory=db)
    first = await service.governance_scope("u1", "t1", [])
    await project(service)
    assert (await service.governance_scope("u1", "t1", []))["governance_revision"] == first["governance_revision"]
    await service.invalidate("u1", "t1", ["m1"])
    assert (await service.governance_scope("u1", "t1", []))["governance_revision"] != first["governance_revision"]


@pytest.mark.asyncio
async def test_new_unrelated_active_memory_does_not_invalidate_context_summary(db):
    service = HistoryService(session_factory=db)
    before = (await service.governance_scope("u1", "t1", []))["governance_revision"]
    async with db() as session:
        session.add(StructuredMemoryEntry(id="new-memory", user_id="u1", project_id="p1", scope="project",
            kind="preference", content="偏好新增图表", content_hash=digest("偏好新增图表"), source_time=utcnow(), status="active"))
    assert (await service.governance_scope("u1", "t1", []))["governance_revision"] == before


@pytest.mark.asyncio
async def test_unreviewed_subtask_never_handed_off(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service, subtask_id="child", review_status="pending"))["refs"]["m1"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref, assigned_refs=[ref])
    assert not (await service.search("u1", "t1", "48"))["matches"]


@pytest.mark.asyncio
async def test_system_reasoning_credentials_excluded(db):
    service = HistoryService(session_factory=db)
    result = await service.project_messages("u1", "t1", "r1", [SystemMessage(id="s", content="secret system"),
        AIMessage(id="a", content=[{"type": "reasoning", "text": "hidden chain"}, {"type": "text", "text": "visible"}],
                  additional_kwargs={"reasoning_content": "hidden provider"}),
        ToolMessage(id="t", tool_call_id="c", content='{"output":"public","api_key":"sk-password123","reasoning_content":"hidden"}')])
    assert "s" not in result["refs"]
    assert (await service.read("u1", "t1", result["refs"]["a"]))["content"] == "visible"
    body = (await service.read("u1", "t1", result["refs"]["t"]))["content"]
    assert "public" in body and "hidden" not in body and "password" not in body


@pytest.mark.asyncio
async def test_semantic_ids_revalidated_and_fault_degrades_to_keyword(db):
    class Vector:
        calls = 0
        async def search(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise TimeoutError("do not leak credential")
            return ["nonexistent", foreign_id]
    service = HistoryService(session_factory=db, vector_index=Vector())
    await service.project_messages("u2", "t2", "r2", [HumanMessage(id="foreign", content="secret unrelated")])
    async with db() as session:
        foreign_id = (await session.scalar(select(Chunk).where(Chunk.thread_id == "t2"))).id
    await project(service)
    result = await service.search("u1", "t1", "48")
    assert len(result["matches"]) == 1 and result["degraded"] is None
    result = await service.search("u1", "t1", "48")
    assert result["matches"] and result["degraded"] == "semantic_unavailable:TimeoutError"


@pytest.mark.asyncio
async def test_reference_tamper_and_cross_page_cursor_rejected(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service, "原文" * 1500))["refs"]["m1"]
    with pytest.raises(ValueError):
        await service.read("u1", "t1", ref[:-1] + ("0" if ref[-1] != "0" else "1"))
    page = await service.read("u1", "t1", ref)
    with pytest.raises(ValueError):
        await service.read("u1", "t3", ref, cursor=page["next_cursor"])
    with pytest.raises(ValueError):
        await service.read("u1", "t1", ref, cursor="broken")


@pytest.mark.asyncio
async def test_partial_index_and_resumable_backfill(db):
    service = HistoryService(session_factory=db)
    class Reader:
        seen = []
        async def page(self, thread_id, *, cursor, limit):
            self.seen.append(cursor)
            if cursor is None:
                return {"messages": [{"id": "old1", "role": "user", "content": "旧来源1"}], "next_cursor": "page2", "checkpoint_id": "cp"}
            assert cursor == "page2"
            return {"messages": [{"id": "old2", "role": "user", "content": "旧来源2"}], "next_cursor": None, "checkpoint_id": "cp"}
    reader = Reader()
    assert not (await service.coverage("u1", "t1"))["complete"]
    assert not (await service.backfill("u1", "t1", reader, max_pages=1))["complete"]
    assert not (await service.coverage("u1", "t1"))["complete"]
    assert (await service.backfill("u1", "t1", reader, max_pages=1))["complete"]
    assert (await service.coverage("u1", "t1"))["complete"]
    assert reader.seen == [None, "page2"]
    assert (await service.backfill("u1", "t1", reader))["pages"] == 0


@pytest.mark.asyncio
async def test_index_jobs_retry_safe_and_stop_after_success(db):
    class Vector:
        calls = 0
        async def upsert_chunk(self, chunk):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError()
    vector = Vector()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    assert await service.process_index_jobs() == 0
    assert await service.process_index_jobs() == 1
    assert await service.process_index_jobs() == 0
    assert vector.calls == 2


@pytest.mark.asyncio
async def test_coverage_requires_saved_checkpoint_and_detects_stale_projection(db):
    service = HistoryService(session_factory=db)
    result = await service.project_messages("u1", "t1", "r1", [HumanMessage(id="m", content="尚未绑定checkpoint")])
    assert result["refs"] and not result["coverage"]["complete"]
    await project(service)
    assert (await service.coverage("u1", "t1", expected_checkpoint_id="controlled-checkpoint"))["complete"]
    stale = await service.coverage("u1", "t1", expected_checkpoint_id="newer-checkpoint")
    assert not stale["complete"] and stale["keyword"] == "stale"


def test_backfill_script_defaults_to_plan_without_apply():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts/context_history_backfill.py"
    spec = importlib.util.spec_from_file_location("context_history_backfill_test", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    args = script.parser().parse_args(["--user-id", "u1", "--thread-id", "t1"])
    assert not args.apply and not args.index_vectors


@pytest.mark.asyncio
async def test_search_response_budget_and_stable_search_cursor(db):
    service = HistoryService(session_factory=db)
    await service.project_messages("u1", "t1", "r1", [HumanMessage(id=f"m{i}", content=f"预算{i} " + "准确原文" * 1000) for i in range(12)], checkpoint_id="cp")
    page = await service.search("u1", "t1", "预算", limit=8)
    assert len(json.dumps(page, ensure_ascii=False)) < 3500
    assert page["next_cursor"]
    assert len(page["next_cursor"]) < 50
    from app.agent.context.budget import stable_json
    assert service.meter.text(stable_json(page)) <= 2000
    with pytest.raises(ValueError, match="scope"):
        await service.search("u1", "t1", "别的查询", cursor=page["next_cursor"])


@pytest.mark.asyncio
async def test_degraded_search_cursor_keeps_downgrade_and_authorization(db):
    class BrokenVector:
        async def search(self, *args, **kwargs):
            raise TimeoutError()
    service = HistoryService(session_factory=db, vector_index=BrokenVector())
    await service.project_messages("u1", "t1", "r1", [HumanMessage(id=f"m{i}", content=f"预算{i} " + "中文" * 1000) for i in range(4)], checkpoint_id="cp")
    first = await service.search("u1", "t1", "预算")
    assert first["next_cursor"]
    second = await service.search("u1", "t1", "预算", cursor=first["next_cursor"])
    assert second["degraded"] == first["degraded"] == "semantic_unavailable:TimeoutError"
    with pytest.raises(ValueError, match="scope"):
        await service.search("u1", "t1", "预算", cursor=first["next_cursor"], assigned_refs=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["中文原文🙂" * 2000, "English original text " * 2000], ids=["chinese-emoji", "english"])
async def test_read_entire_serialized_response_obeys_conservative_meter(db, content):
    from app.agent.context.budget import stable_json
    service = HistoryService(session_factory=db)
    ref = (await project(service, content))["refs"]["m1"]
    result = await service.read("u1", "t1", ref)
    assert service.meter.text(stable_json(result)) <= 2000
    assert result["content"] == content[result["start"]:result["end"]]
    assert result["next_cursor"]


@pytest.mark.asyncio
async def test_pending_subtask_own_context_uses_server_supplied_scope(db):
    service = HistoryService(session_factory=db)
    message = HumanMessage(id="child-goal", content="专业任务自己的目标", additional_kwargs={"run_id": "r1", "subtask_id": "child-a", "review_status": "pending"})
    await service.project_messages("u1", "t1", "r1", [message], checkpoint_id="cp")
    own = await service.governance_scope("u1", "t1", [message], own_subtask_id="child-a")
    assert not own["blocked_message_ids"] and own["ready_message_ids"] == ["child-goal"]
    other = await service.governance_scope("u1", "t1", [message], own_subtask_id="child-b")
    assert other["blocked_message_ids"] == ["child-goal"]
    parent = await service.governance_scope("u1", "t1", [message])
    assert parent["blocked_message_ids"] == ["child-goal"]


@pytest.mark.asyncio
async def test_pending_own_message_remains_unavailable_to_search_read(db):
    service = HistoryService(session_factory=db)
    reference = (await project(service, "pending结果", subtask_id="child-a", review_status="pending"))["refs"]["m1"]
    assert not (await service.search("u1", "t1", "pending", assigned_refs=[reference]))["matches"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", reference, assigned_refs=[reference])


@pytest.mark.asyncio
async def test_subtask_acceptance_is_recovered_from_authority_without_sync_hook(db):
    service = HistoryService(session_factory=db)
    message = AIMessage(id="child-final", content="已审核结果精确值0.123", additional_kwargs={"run_id": "child-a", "subtask_id": "child-a", "review_status": "pending"})
    result = await service.project_messages("u1", "t1", "r1", [message], checkpoint_id="child-cp")
    ref = result["refs"]["child-final"]
    before = await service.governance_scope("u1", "t1", [message])
    assert before["blocked_message_ids"] == ["child-final"]
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref, assigned_refs=[ref])
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.status = "completed"
        child.result = {"review": {"status": "accepted"}, "handoff": {"status": "completed"}}
    # Simulate process interruption after durable review and before projection
    # sync. Every access must recheck authority and recover the missing update.
    assert (await service.read("u1", "t1", ref, assigned_refs=[ref]))["content"] == message.content
    found = await service.search("u1", "t1", "0.123", assigned_refs=[ref])
    assert found["matches"][0]["review_status"] == "accepted"
    after = await service.governance_scope("u1", "t1", [message])
    assert after["governance_revision"] != before["governance_revision"]
    assert not after["blocked_message_ids"]
    async with db() as session:
        source = await session.scalar(select(Source).where(Source.message_id == "child-final"))
        assert source.review_status == "accepted"


@pytest.mark.asyncio
async def test_review_revocation_immediately_blocks_previously_accepted_reference(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service, "可撤销专业结论", subtask_id="child-a"))["refs"]["m1"]
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.status, child.result = "completed", {"review": {"status": "accepted"}}
    await service.sync_subtask_review("u1", "t1", "child-a")
    assert (await service.read("u1", "t1", ref))["content"]
    before = (await service.governance_scope("u1", "t1", []))["governance_revision"]
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.result = {"review": {"status": "blocked"}}
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)
    assert not (await service.search("u1", "t1", "专业结论"))["matches"]
    assert (await service.governance_scope("u1", "t1", []))["governance_revision"] != before


@pytest.mark.asyncio
@pytest.mark.parametrize("lifecycle,review", [("running", "accepted"), ("failed", "accepted"), ("completed", "blocked")])
async def test_untrusted_review_metadata_cannot_certify_child_output(db, lifecycle, review):
    service = HistoryService(session_factory=db)
    ref = (await project(service, "伪造accepted", subtask_id="child-a", review_status="accepted"))["refs"]["m1"]
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.status, child.result = lifecycle, {"review": {"status": review}}
    await service.sync_subtask_review("u1", "t1", "child-a")
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)


@pytest.mark.asyncio
async def test_subtask_review_parent_ownership_is_mandatory(db):
    service = HistoryService(session_factory=db)
    ref = (await project(service, "跨父任务结论", subtask_id="child-a", review_status="accepted"))["refs"]["m1"]
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.status, child.result, child.parent_run_id = "completed", {"review": {"status": "accepted"}}, "r2"
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)


@pytest.mark.asyncio
async def test_accepted_child_reference_cannot_restore_forgotten_parent_run(db):
    service = HistoryService(session_factory=db)
    message = AIMessage(id="child-derived", content="旧输入的派生专业结论", additional_kwargs={"run_id": "child-a", "subtask_id": "child-a"})
    ref = (await service.project_messages("u1", "t1", "r1", [message], checkpoint_id="cp"))["refs"]["child-derived"]
    async with db() as session:
        child = await session.get(AgentSubtask, "child-a")
        child.status, child.result = "completed", {"review": {"status": "accepted"}}
        session.add(MemorySuppression(user_id="u1", scope_key="p1", key="origin:user_run:r1", entry_id="forgotten"))
    with pytest.raises(PermissionError):
        await service.read("u1", "t1", ref)


@pytest.mark.asyncio
async def test_history_vector_manifest_and_scope_indexes_are_independent():
    from types import SimpleNamespace
    from app.agent.context.history_index import HistoryVectorIndex, HISTORY_MANIFEST_ID
    from app.agent.memory.index import MANIFEST_ID
    class Client:
        indexes = []
        points = {}
        created = False
        async def collection_exists(self, name):
            return self.created
        async def create_collection(self, **kwargs):
            self.created = True
            self.name = kwargs["collection_name"]
            self.vectors = kwargs["vectors_config"]
        async def upsert(self, **kwargs):
            for point in kwargs["points"]:
                self.points[point.id] = point
        async def get_collection(self, name):
            return SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=self.vectors)))
        async def retrieve(self, **kwargs):
            return [self.points[identifier] for identifier in kwargs["ids"] if identifier in self.points]
        async def create_payload_index(self, **kwargs):
            self.indexes.append(kwargs["field_name"])
        async def delete(self, **kwargs):
            self.last_delete = kwargs
    client = Client()
    index = HistoryVectorIndex(client=client, dimension=2, model="test-model", endpoint="test-endpoint")
    space = await index.initialize()
    assert space.collection.startswith("history_v1_")
    assert set(client.indexes) == {"user_id", "thread_id", "source_id", "chunk_id"}
    assert HISTORY_MANIFEST_ID != MANIFEST_ID
    assert client.points[HISTORY_MANIFEST_ID].payload == {"history_manifest": space.manifest}
    await index.initialize(create=False)
    assert len(client.indexes) == 4
    await index.delete_source("u1", "t1", "source1")
    conditions = client.last_delete["points_selector"].filter.must
    assert [(item.key, item.match.value) for item in conditions] == [
        ("user_id", "u1"), ("thread_id", "t1"), ("source_id", "source1")]
    await index.delete_thread("u1", "t1")
    assert [(item.key, item.match.value) for item in client.last_delete["points_selector"].filter.must] == [
        ("user_id", "u1"), ("thread_id", "t1")]


@pytest.mark.asyncio
async def test_tool_result_blob_dedup_and_call_conflict(db, monkeypatch, tmp_path):
    from app.agent.runtime import tool_results
    monkeypatch.setattr(tool_results, "session_scope", db)
    monkeypatch.setattr(tool_results.settings, "artifact_dir", str(tmp_path))
    args = dict(run_id="r1", thread_id="t1", user_id="u1", content='{"output":"same"}')
    first = await tool_results.persist_tool_result(**args, tool_call_id="c1")
    assert first == await tool_results.persist_tool_result(**args, tool_call_id="c1")
    second = await tool_results.persist_tool_result(**args, tool_call_id="c2")
    assert first["artifact_id"] != second["artifact_id"]
    async with db() as session:
        rows = list(await session.scalars(select(Artifact)))
        assert rows[0].path == rows[1].path
    assert first["url"].endswith("?download=true")
    with pytest.raises(ValueError, match="conflicting"):
        await tool_results.persist_tool_result(**{**args, "content": "changed"}, tool_call_id="c1")
    with pytest.raises(PermissionError):
        await tool_results.persist_tool_result(**{**args, "user_id": "u2"}, tool_call_id="c3")


def test_rrf_deduplicates_and_promotes_cross_channel_agreement():
    assert rrf(["a", "b", "b"], ["b", "c"])[0] == "b"


@pytest.mark.parametrize("value", ["api_key=some-password", "Bearer abcdefghijklmnop", "sk-abcdef123456", '{"password":"hidden"}', '{"thinking":"hidden"}'])
def test_credentials_and_reasoning_are_redacted(value):
    result = safe_text(value)
    assert "hidden" not in result and "abcdefghijklmnop" not in result and "some-password" not in result and "sk-abcdef123456" not in result


@pytest.mark.asyncio
async def test_empty_ai_tool_call_keeps_exact_public_parameters_without_provider_reasoning(db):
    service = HistoryService(session_factory=db)
    message = AIMessage(id="exact-call", content="", tool_calls=[{"id": "c-exact", "name": "search",
        "args": {"threshold": 0.123456789, "batch_size": 16, "query": "中文术语QLoRA",
                 "nested": {"password": "nested-password-secret", "keep": 42}, "api_key": "private-key",
                 "reasoning_content": "hidden-thought"}}],
        additional_kwargs={"reasoning_content": "provider-secret-reasoning", "password": "provider-password"})
    projection = await service.project_messages("u1", "t1", "r1", [message], checkpoint_id="cp")
    ref = projection["refs"]["exact-call"]
    source = await service.read("u1", "t1", ref)
    content = json.loads(source["content"])
    call = content["tool_calls"][0]
    assert set(call) == {"id", "name", "args"}
    assert call["args"] == {"threshold": 0.123456789, "batch_size": 16, "query": "中文术语QLoRA", "nested": {"keep": 42}}
    assert "provider-" not in source["content"] and "hidden-thought" not in source["content"]
    assert source["locator"]["redacted"] and source["locator"]["message_fields"] == ["content", "tool_calls"]
    scope = await service.governance_scope("u1", "t1", [message])
    assert scope["ready_message_ids"] == ["exact-call"]
    assert (await service.search("u1", "t1", "0.123456789"))["matches"]
    assert not (await service.search("u1", "t1", "provider-secret-reasoning"))["matches"]


@pytest.mark.parametrize("value", [
    '{"nested":{"password":"mysecret","api_key":"anothersecret","keep":42}}',
    '公开前缀 {"password":"mysecret with spaces","keep":42}',
    '{"payload":"{\\"password\\":\\"mysecret\\",\\"keep\\":42}"}',
    '{"nested":[{"authorization":"mysecret","reasoning_content":"internalreasoning","keep":42}]}',
])
def test_nested_json_and_quoted_credentials_are_not_projected(value):
    text = safe_text(value)
    assert "mysecret" not in text and "anothersecret" not in text and "internalreasoning" not in text
    assert "42" in text


class LifecycleVector:
    def __init__(self):
        self.events = []
    async def upsert_chunk(self, chunk):
        self.events.append(("index", chunk["source_id"]))
    async def delete_thread(self, user_id, thread_id):
        self.events.append(("delete_thread", user_id, thread_id))
    async def delete_source(self, user_id, thread_id, source_id):
        self.events.append(("delete_source", user_id, thread_id, source_id))


async def tombstone(service, db):
    async with db() as session:
        thread = await session.get(Thread, "t1")
        thread.metadata_json = {"deleted_at": utcnow().isoformat()}
        await service.queue_thread_deletion(session, "u1", "t1")


@pytest.mark.asyncio
async def test_thread_cleanup_is_queued_transactionally_and_precedes_index(db):
    vector = LifecycleVector()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    await tombstone(service, db)
    async with db() as session:
        await service.queue_thread_deletion(session, "u1", "t1")
        jobs = list(await session.scalars(select(Job).where(Job.operation == "delete_thread")))
        assert len(jobs) == 1
    assert await service.process_index_jobs() == 1
    assert vector.events == [("delete_thread", "u1", "t1")]
    assert await service.process_index_jobs() == 0


@pytest.mark.asyncio
async def test_index_worker_detects_tombstone_even_if_cleanup_hook_was_missed(db):
    vector = LifecycleVector()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    async with db() as session:
        thread = await session.get(Thread, "t1")
        thread.metadata_json = {"deleted_at": utcnow().isoformat()}
    assert await service.process_index_jobs() == 0
    assert not vector.events
    assert await service.process_index_jobs() == 1
    assert vector.events == [("delete_thread", "u1", "t1")]


@pytest.mark.asyncio
async def test_delete_failure_remains_retryable_without_resuming_index(db):
    class Flaky(LifecycleVector):
        attempts = 0
        async def delete_thread(self, user_id, thread_id):
            self.attempts += 1
            if self.attempts == 1:
                raise TimeoutError("must not expose provider details")
            await super().delete_thread(user_id, thread_id)
    vector = Flaky()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    await tombstone(service, db)
    assert await service.process_index_jobs() == 0
    async with db() as session:
        job = await session.scalar(select(Job).where(Job.operation == "delete_thread"))
        assert job.status == "pending" and job.attempts == 1 and job.error == "TimeoutError"
    assert await service.process_index_jobs() == 1
    assert vector.events == [("delete_thread", "u1", "t1")]


@pytest.mark.asyncio
async def test_source_invalidation_queues_scoped_cleanup_before_index(db):
    vector = LifecycleVector()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    await service.invalidate("u1", "t1", ["m1"], status="forgotten")
    assert await service.process_index_jobs() == 1
    assert len(vector.events) == 1 and vector.events[0][:3] == ("delete_source", "u1", "t1")
    assert await service.process_index_jobs() == 0


@pytest.mark.asyncio
async def test_late_index_write_rearms_deleted_thread_cleanup(db):
    class Late(LifecycleVector):
        async def upsert_chunk(self, chunk):
            await super().upsert_chunk(chunk)
            await tombstone(service, db)
    vector = Late()
    service = HistoryService(session_factory=db, vector_index=vector)
    await project(service)
    assert await service.process_index_jobs() == 1
    assert await service.process_index_jobs() == 1
    assert vector.events[0][0] == "index" and vector.events[1] == ("delete_thread", "u1", "t1")


@pytest.mark.asyncio
async def test_stale_delete_ack_cannot_erase_new_cleanup_generation(db):
    class Late(LifecycleVector):
        rearmed = False
        async def delete_thread(self, user_id, thread_id):
            await super().delete_thread(user_id, thread_id)
            if not self.rearmed:
                self.rearmed = True
                async with db() as session:
                    await service._queue_cleanup(session, user_id, thread_id, reset=True)
    vector = Late()
    service = HistoryService(session_factory=db, vector_index=vector)
    await tombstone(service, db)
    await service.process_index_jobs()
    async with db() as session:
        job = await session.scalar(select(Job).where(Job.operation == "delete_thread"))
        assert job.status == "pending" and job.cursor["generation"] == 1
    await service.process_index_jobs()
    assert len(vector.events) == 2


@pytest.mark.asyncio
async def test_tombstone_cleanup_hook_rejects_active_or_foreign_thread(db):
    service = HistoryService(session_factory=db)
    async with db() as session:
        with pytest.raises(PermissionError):
            await service.queue_thread_deletion(session, "u1", "t1")
        with pytest.raises(PermissionError):
            await service.queue_thread_deletion(session, "u1", "t2")
