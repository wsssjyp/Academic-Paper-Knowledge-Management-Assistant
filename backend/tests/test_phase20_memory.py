"""Work-note boundary and recovery tests; no model, MCP or sandbox."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from langgraph.store.memory import InMemoryStore
from app.agent.memory.backends import MemoryBackendRouter
from app.agent.memory.updates import (MemoryUpdateMiddleware, NotesService, digest,
    merge_patch, split_sections, render_sections)


@pytest.mark.asyncio
async def test_virtual_store_routes_explicit_user_namespace_and_exact_unicode():
    store = InMemoryStore()
    router = MemoryBackendRouter(store, "alice", "project-1")
    session = object()
    router.validate = AsyncMock()
    path, content = "/memories/projects/project-1/achievement.md", "## 章节进展\n\n候选待确认\n"
    await router.commit(path, content, session)
    assert await router.read(path, session) == content
    assert await MemoryBackendRouter(store, "bob").read("/memories/achievement.md", session) is None
    item = await store.aget(("alice", "memory", "files"), "/projects/project-1/achievement.md")
    assert item is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/tmp/x", "/memories/../achievement.md", "/memories/projects/other/achievement.md",
    "/memories/projects/project-1/secrets.md", "/memories\\achievement.md"])
async def test_unauthorized_virtual_path_is_rejected(path):
    router = MemoryBackendRouter(InMemoryStore(), "alice", "project-1")
    with pytest.raises(HTTPException) as failure:
        await router.read(path, object())
    assert failure.value.status_code == 403


@pytest.mark.asyncio
async def test_current_project_path_still_checks_database_ownership(monkeypatch):
    require = AsyncMock(side_effect=HTTPException(404, "missing"))
    monkeypatch.setattr("app.repositories.memory_updates.require_project", require)
    router = MemoryBackendRouter(InMemoryStore(), "alice", "project-1")
    with pytest.raises(HTTPException):
        await router.read("/memories/projects/project-1/achievement.md", object())
    require.assert_awaited_once()


def test_human_sections_survive_and_agent_suggestions_remain_pending():
    sections = {"章节进展": {"content": "人工纠正：实验尚未完成", "owner": "human"},
        "待补事实": {"content": "旧数据", "owner": "agent"}}
    result = merge_patch(sections, {"章节进展": "候选待确认", "待补事实": "新数据"})
    assert result["章节进展"] == sections["章节进展"]
    assert result["待补事实"]["content"] == "新数据"
    assert "待确认" in result["自动同步建议（待确认）"]["content"]
    assert sections["待补事实"]["content"] == "旧数据"


def test_duplicate_headings_are_not_silently_overwritten():
    with pytest.raises(HTTPException):
        split_sections("## 目标\nA\n## 目标\nB")


@pytest.mark.asyncio
async def test_registration_failure_does_not_fail_completed_draft():
    service = SimpleNamespace(reconcile_run=AsyncMock(side_effect=RuntimeError("database unavailable")))
    state = {"thread_data": {"user_id": "alice"}, "control": {"run_id": "r1", "project_id": "p1"},
        "final_answer": {"summary": "已经生成候选稿"}}
    result = await MemoryUpdateMiddleware(service).after_agent(state)
    assert result["memory_sync"]["status"] == "registration_pending"
    assert result["memory_sync"]["source_event_id"] == "run:r1:completed"
    assert state["final_answer"]["summary"] == "已经生成候选稿"


@pytest.mark.asyncio
async def test_before_agent_loads_bound_project_even_without_sandbox_task():
    service = SimpleNamespace(get=AsyncMock(return_value={"content": "项目笔记", "sync_status": "pending", "update_jobs": []}))
    state = {"thread_data": {"user_id": "alice"}, "control": {"project_id": "p1"}}
    result = await MemoryUpdateMiddleware(service).before_agent(state)
    service.get.assert_awaited_once_with("alice", "p1")
    assert result["memory"]["work_notes"]["content"] == "项目笔记"


@pytest.mark.asyncio
async def test_revision_conflict_rejects_store_mutation(monkeypatch):
    service = NotesService()
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(add=lambda row: pytest.fail("must not create revision"))
    monkeypatch.setattr("app.agent.memory.updates.session_scope", scope)
    service._document = AsyncMock(return_value=SimpleNamespace(revision=3))
    service._recover = AsyncMock()
    with pytest.raises(HTTPException) as failure:
        await service._commit("alice", "p1", 2, {}, "human", {})
    assert failure.value.status_code == 409
    service._recover.assert_not_awaited()


@pytest.mark.asyncio
async def test_prepared_write_reconciles_store_hash_before_commit(monkeypatch):
    from app.agent.memory.updates import MemoryRevision
    content = "## 进展\n\n候选待确认\n"
    revision = SimpleNamespace(revision=2, content=content, content_hash=digest(content), status="prepared")
    document = SimpleNamespace(id="d1", path="/memories/achievement.md", revision=1, content_hash=digest("old"))
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(scalar=AsyncMock(return_value=revision))
    monkeypatch.setattr("app.agent.memory.updates.session_scope", scope)
    service = NotesService()
    router = SimpleNamespace(read=AsyncMock(side_effect=["old", content]), commit=AsyncMock())
    service._document = AsyncMock(return_value=document)
    service.router = lambda *args: router
    await service._recover("alice", None)
    router.commit.assert_awaited_once()
    assert document.revision == 2
    assert revision.status == "committed"


@pytest.mark.asyncio
async def test_worker_failure_only_schedules_note_retry(monkeypatch):
    job = SimpleNamespace(id="job-1")
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(get=AsyncMock(return_value=None))
    monkeypatch.setattr("app.agent.memory.updates.session_scope", scope)
    monkeypatch.setattr("app.agent.memory.updates.claim_jobs", AsyncMock(return_value=[job]))
    failed = AsyncMock()
    monkeypatch.setattr("app.agent.memory.updates.fail_job", failed)
    service = NotesService()
    service._apply_job = AsyncMock(side_effect=RuntimeError("store unavailable"))
    assert await service.process_pending(1) == 1
    assert failed.await_args.args[1] == "job-1"


@pytest.mark.asyncio
async def test_candidate_facts_never_infer_accepted_from_assistant_claim(monkeypatch):
    project = SimpleNamespace(name="实验", current_version_id="v1")
    version = SimpleNamespace(id="v1", reason="template", files={"main.tex": ""}, main_file=None, missing_facts=[], source_ids=[])
    candidate = SimpleNamespace(path="main.tex", status="pending", id="c1", base_version_id="v1", missing_facts=[], source_ids=[])
    monkeypatch.setattr("app.agent.memory.updates.require_project", AsyncMock(return_value=project))
    from app.models.workspace import WorkspaceVersion
    session = SimpleNamespace(get=AsyncMock(side_effect=lambda model, key: version if model is WorkspaceVersion else None), scalars=AsyncMock(return_value=[candidate]))
    patch = await NotesService()._facts_patch(session, "alice", "p1")
    assert "候选待确认" in patch["章节进展"]
    assert "候选已接受" not in patch["章节进展"]
    assert "尚未接受论文正文" in patch["章节进展"]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['draft_updated', 'draft_accept'])
async def test_draft_operations_register_memory_job_in_same_transaction(monkeypatch, kind):
    from app.workspaces.service import WorkspaceService
    register = AsyncMock()
    monkeypatch.setattr('app.repositories.memory_updates.register_event', register)
    session = SimpleNamespace(add=lambda row: None)
    project = SimpleNamespace(id='p1', user_id='alice')
    await WorkspaceService().log(session, project, kind, revision=5)
    register.assert_awaited_once()
    assert register.call_args.args == (session,)
    assert register.call_args.kwargs['user_id'] == 'alice'
    assert register.call_args.kwargs['sources']['kind'] == kind


@pytest.mark.asyncio
async def test_read_registers_reconciliation_for_preexisting_draft(monkeypatch):
    project = SimpleNamespace(current_version_id='v1')
    head = SimpleNamespace(revision=5)
    session = SimpleNamespace(get=AsyncMock(return_value=head), scalars=AsyncMock(return_value=[]))
    @asynccontextmanager
    async def scope(*args):
        yield session
    monkeypatch.setattr('app.agent.memory.updates.session_scope', scope)
    monkeypatch.setattr('app.agent.memory.updates.user_execution_lock', scope)
    monkeypatch.setattr('app.agent.memory.updates.require_project', AsyncMock(return_value=project))
    register = AsyncMock()
    monkeypatch.setattr('app.agent.memory.updates.register_event', register)
    service = NotesService()
    service._ensure = AsyncMock(return_value={'revision': 1, 'content': 'old notes'})
    await service.get('alice', 'p1')
    first = register.call_args.kwargs['source_event_id']
    await service.get('alice', 'p1')
    assert register.call_args.kwargs['source_event_id'] == first
    head.revision = 6
    await service.get('alice', 'p1')
    assert register.call_args.kwargs['source_event_id'] != first
    assert register.call_args.kwargs['sources']['draft_revision'] == 6


@pytest.mark.asyncio
async def test_workspace_facts_include_saved_template_without_accepting_it(monkeypatch):
    from app.models.workspace import WorkspaceVersion
    project = SimpleNamespace(name="论文", current_version_id="v1")
    version = SimpleNamespace(id="v1", reason="template", main_file=None,
        files={"main.tex": "default"}, missing_facts=[], source_ids=[])
    draft = SimpleNamespace(revision=5, base_version_id="v1", main_file="template.tex",
        files={"template.tex": r"\documentclass{article}\begin{document}Text\end{document}"},
        assets={"fonts/simsun.ttc": {}})
    monkeypatch.setattr("app.agent.memory.updates.require_project", AsyncMock(return_value=project))
    session = SimpleNamespace(get=AsyncMock(side_effect=lambda model, key: version if model is WorkspaceVersion else draft),
        scalar=AsyncMock(return_value=draft), scalars=AsyncMock(return_value=[]))
    patch = await NotesService()._facts_patch(session, "alice", "p1")
    facts = patch["章节进展"]
    assert "正式版本：v1" in facts and "正式主文件：main.tex" in facts
    assert "当前草稿修订：5" in facts and "草稿主文件：template.tex" in facts
    assert "project_draft_read" in facts and "草稿不代表已接受" in facts
    assert "Text" not in facts and "fonts/simsun.ttc" not in facts
    draft.files["template.tex"] = "% \\documentclass{article}\nOnly a section"
    patch = await NotesService()._facts_patch(session, "alice", "p1")
    assert "project_draft_read" in patch["章节进展"]


@pytest.mark.asyncio
async def test_memory_read_tool_does_not_expose_writes_or_accept_model_owner_ids(monkeypatch):
    from app.agent.tools.capabilities import ToolRegistry, ToolContext
    from app.agent.memory.backends import register_memory_tools
    @asynccontextmanager
    async def scope():
        yield object()
    monkeypatch.setattr("app.db.session_scope", scope)
    project_check = AsyncMock()
    monkeypatch.setattr("app.repositories.memory_updates.require_project", project_check)
    router = SimpleNamespace(read=AsyncMock(return_value="事实笔记"))
    service = SimpleNamespace(router=lambda user_id, project_id: router)
    registry = ToolRegistry()
    register_memory_tools(registry, service)
    assert [spec.name for spec in registry.list()] == ["memory_read", "memory_search", "memory_suggest"]
    assert registry.get("memory_suggest").idempotent
    spec = registry.get("memory_read")
    assert spec.read_only and "user_id" not in spec.args_schema.model_fields
    args = spec.args_schema(path="/memories/projects/p1/achievement.md")
    context = ToolContext(user_id="alice", project_id="p1")
    result = await spec.handler(args, context)
    assert result["reference_data"] and result["content"] == "事实笔记"
    project_check.assert_awaited_once_with(project_check.await_args.args[0], "alice", "p1")
    with pytest.raises(HTTPException):
        await spec.handler(args, ToolContext(user_id="alice", project_id="p1", read_only_scope=True))


@pytest.mark.asyncio
async def test_successful_update_event_uses_stable_key_and_is_idempotent(monkeypatch):
    event = AsyncMock()
    monkeypatch.setattr("app.repositories.events.event_repository.append", event)
    job = SimpleNamespace(id="j1", sources={"run_id": "r1"}, user_id="alice", project_id="p1",
        attempts=2, source_event_id="run:r1:completed", status="applied", error=None)
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(user_id="alice")),
        scalar=AsyncMock(side_effect=[None, "event-already-exists"]))
    service = NotesService()
    await service._event(session, job, "memory.updated")
    await service._event(session, job, "memory.updated")
    assert event.await_count == 1
    assert event.await_args.kwargs["event_key"] == "memory.updated:j1:applied"


def test_research_patch_requires_real_sources_and_labels_inferences():
    from app.agent.memory.updates import validate_research_patch
    sources = {"user": {"kind": "user", "content": "请采用三章结构"},
        "answer": {"kind": "assistant_suggestion", "content": "建议实验对比"}}
    patch = validate_research_patch([
        {"section": "研究目标与约束", "content": "三章结构", "sources": ["user"], "kind": "user_fact"},
        {"section": "下一步行动", "content": "做实验对比", "sources": ["answer"], "kind": "suggestion"},
    ], sources)
    assert "用户明确提供" in patch["研究目标与约束"]
    assert "不代表已执行或正文已接受" in patch["下一步行动"]
    for item in (
        {"section": "章节进展", "content": "已接受", "sources": ["answer"], "kind": "suggestion"},
        {"section": "下一步行动", "content": "x", "sources": ["missing"], "kind": "suggestion"},
        {"section": "研究目标与约束", "content": "编造的用户要求", "sources": ["user"], "kind": "user_fact"},
    ):
        with pytest.raises(ValueError):
            validate_research_patch([item], sources)


@pytest.mark.asyncio
async def test_extraction_uses_only_note_model_and_returns_validated_patch(monkeypatch):
    from langchain_core.messages import AIMessage
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content='[{"section":"下一步行动","content":"核对来源","sources":["input"],"kind":"suggestion"}]')))
    monkeypatch.setattr("app.agent.llm.build_chat_model", lambda: model)
    patch = await NotesService()._extract_research_patch({"input": {"kind": "user", "content": "检查证据"}}, {"content": ""})
    assert "核对来源" in patch["下一步行动"]
    assert model.ainvoke.await_count == 1


@pytest.mark.asyncio
async def test_old_job_retry_cannot_replace_newer_research_source():
    service = NotesService()
    old = SimpleNamespace(id="old", user_id="u", input_json={"project_id": "p"}, status="completed")
    session = SimpleNamespace(get=AsyncMock(return_value=old), scalar=AsyncMock(return_value="new"))
    job = SimpleNamespace(user_id="u", project_id="p", sources={"kind": "run_completed", "run_id": "old"})
    assert not await service._is_latest_research_source(session, job)
    session.scalar.return_value = "old"
    assert await service._is_latest_research_source(session, job)
    old.status = "running"
    with pytest.raises(RuntimeError, match="has not committed"):
        await service._is_latest_research_source(session, job)


def test_new_budget_preserves_existing_research_topic_and_data_constraints():
    from app.agent.memory.updates import preserve_research_entries, validate_research_patch
    sections = {"研究目标与约束": {"content": "研究主题A；仅用公开数据", "owner": "agent"}}
    sources = {"new-input": {"kind": "user", "content": "预算500元"}}
    additions = validate_research_patch([{"section": "研究目标与约束", "content": "预算500元",
        "kind": "user_fact", "sources": ["new-input"]}], sources)
    result = merge_patch(sections, preserve_research_entries(sections, additions))
    content = result["研究目标与约束"]["content"]
    assert "研究主题A" in content and "仅用公开数据" in content and "预算500元" in content
