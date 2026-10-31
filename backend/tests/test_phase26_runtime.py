"""Offline pipeline/model-step integration. No real PostgreSQL/Qdrant/model."""
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from app.agent.memory import pipeline
from app.agent.memory.updates import MemoryUpdateMiddleware
from app.agent.runtime.core import AgentRuntime
from app.agent.tools.capabilities import ToolRegistry, ToolSpec, ToolContext
from app.models.orm import utcnow
from app.models.structured_memory import MemorySourceJob
from test_phase26_lifecycle import db, run_source, create  # explicit SQL test substitute


def test_extractor_rejects_inferred_facts_and_fake_corrections():
    source = {"kind": "user_run", "content": "预算两天改为预算一天"}
    with pytest.raises(ValueError, match="quote"):
        pipeline.validate_extraction([{"content": "实验已经完成", "kind": "fact"}], source)
    with pytest.raises(ValueError, match="Correction"):
        pipeline.validate_extraction([{"content": "预算一天", "kind": "fact", "target_id": "old",
            "correction_quote": "fake quote"}], source)
    accepted = pipeline.validate_extraction([{"content": "预算一天", "kind": "fact", "target_id": "old",
        "correction_quote": source["content"]}], source)
    assert accepted[0]["scope"] == "project"


def test_global_preference_requires_actual_explicit_user_scope_and_legacy_stays_pending():
    source = {"kind": "user_run", "content": "用中文回答"}
    result = pipeline.validate_extraction([{"content": "用中文回答", "kind": "preference", "global_explicit": True}], source)
    assert result[0]["scope"] == "project"
    source.update(content="所有项目用中文回答")
    assert pipeline.validate_extraction([{"content": "用中文回答", "kind": "preference", "global_explicit": True}], source)[0]["scope"] == "global"
    source["kind"] = "legacy_revision"
    assert pipeline.validate_extraction([{"content": "用中文回答", "kind": "fact"}], source)[0]["kind"] == "legacy_candidate"


def test_memory_lease_fences_token_and_expiration():
    row = SimpleNamespace(status="working", lease_token="current", lease_until=utcnow() + timedelta(minutes=1))
    assert pipeline.valid_lease(row, "current")
    assert not pipeline.valid_lease(row, "stale")
    row.lease_until = utcnow() - timedelta(seconds=1)
    assert not pipeline.valid_lease(row, "current")


@pytest.mark.asyncio
async def test_before_agent_never_processes_background_model_jobs():
    service = SimpleNamespace(get=AsyncMock(return_value={"content": "notes", "sync_status": "pending", "update_jobs": []}),
        process_project_pending=AsyncMock(side_effect=AssertionError("foreground must not extract")))
    state = {"thread_data": {"user_id": "u"}, "control": {"project_id": "p"}}
    await MemoryUpdateMiddleware(service).before_agent(state)
    service.process_project_pending.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_extraction_runs_outside_transaction_and_stale_worker_cannot_publish(db, monkeypatch):
    from app.agent.memory import structured
    monkeypatch.setattr(pipeline, "session_scope", db)
    monkeypatch.setattr(pipeline, "require_project", structured.require_project)
    await run_source(db, "预算两天")
    await structured.structured_memory.set_mode("u1", "p1", mode="shadow", base_revision=0, idempotency_key="mode")
    async with db() as session:
        row = MemorySourceJob(id="job", user_id="u1", project_id="p1", source_event_id="run:r1:user",
            source_data={"kind": "user_run", "source_id": "r1"}, status="working", attempts=1,
            lease_token="token", lease_until=utcnow() + timedelta(minutes=1))
        session.add(row)
    async def extract(source, **_kwargs):
        assert source["content"] == "预算两天"
        # Simulate another worker reclaiming while model extraction is running.
        async with db() as session:
            row = await session.get(MemorySourceJob, "job")
            row.lease_token = "replacement"
        return pipeline.validate_extraction([{"content": "预算两天", "kind": "fact"}], source)
    result = await pipeline.apply_source({"id": "job", "user_id": "u1", "project_id": "p1",
        "source_event_id": "run:r1:user", "source_data": {"kind": "user_run", "source_id": "r1"},
        "lease_token": "token"}, extractor=extract)
    assert result is False
    assert (await structured.structured_memory.list_entries("u1", "p1"))["items"] == []


@pytest.mark.asyncio
async def test_source_registration_and_actual_user_input_commit_atomically(db, monkeypatch):
    from app.agent.memory import structured
    monkeypatch.setattr(pipeline, "session_scope", db)
    monkeypatch.setattr(pipeline, "require_project", structured.require_project)
    await run_source(db, "训练预算两天")
    await structured.structured_memory.set_mode("u1", "p1", mode="shadow", base_revision=0, idempotency_key="mode")
    async with db() as session:
        job = await pipeline.register_source_event(session, user_id="u1", project_id="p1", source_event_id="run:r1:user",
            source_data={"kind": "user_run", "source_id": "r1"})
        job.status, job.attempts, job.lease_token = "working", 1, "valid"
        job.lease_until = utcnow() + timedelta(minutes=1)
        identifier = job.id
    extractor = AsyncMock(return_value=[{"content": "训练预算两天", "kind": "fact", "fact_key": "budget",
        "target_id": None, "correction_quote": None, "base_revision": 0, "scope": "project", "global_explicit": False}])
    assert await pipeline.apply_source({"id": identifier, "user_id": "u1", "project_id": "p1", "lease_token": "valid",
        "source_data": {"kind": "user_run", "source_id": "r1"}}, extractor=extractor)
    entries = (await structured.structured_memory.list_entries("u1", "p1"))["items"]
    assert entries[0]["status"] == "active"
    async with db() as session:
        assert (await session.get(MemorySourceJob, identifier)).status == "applied"


@pytest.mark.asyncio
async def test_forgotten_source_not_supplemented_as_pending_raw_input(db, monkeypatch):
    from app.agent.memory import structured
    monkeypatch.setattr(pipeline, "session_scope", db)
    monkeypatch.setattr(pipeline, "require_project", structured.require_project)
    source = await run_source(db, "训练预算两天")
    entry = await structured.structured_memory.submit("u1", "p1", content="训练预算两天", source=source, idempotency_key="fact")
    await structured.structured_memory.action("u1", entry["id"], "forget", base_revision=1, idempotency_key="forget")
    async with db() as session:
        await pipeline.register_source_event(session, user_id="u1", project_id="p1", source_event_id="run:r1:user",
            source_data={"kind": "user_run", "source_id": "r1"})
    assert (await pipeline.pending_user_inputs("u1", "p1"))["items"] == []


@pytest.mark.asyncio
async def test_forgotten_source_is_acknowledged_without_model_or_retry_failure(db, monkeypatch):
    from app.agent.memory import structured
    monkeypatch.setattr(pipeline, "session_scope", db)
    monkeypatch.setattr(pipeline, "require_project", structured.require_project)
    source = await run_source(db, "训练预算两天")
    entry = await structured.structured_memory.submit("u1", "p1", content="训练预算两天", source=source, idempotency_key="fact")
    await structured.structured_memory.action("u1", entry["id"], "forget", base_revision=1, idempotency_key="forget")
    await structured.structured_memory.set_mode("u1", "p1", mode="shadow", base_revision=0, idempotency_key="mode")
    async with db() as session:
        row = await pipeline.register_source_event(session, user_id="u1", project_id="p1", source_event_id="run:r1:user",
            source_data={"kind": "user_run", "source_id": "r1"})
        row.status, row.attempts, row.lease_token, row.lease_until = "working", 1, "valid", utcnow() + timedelta(minutes=1)
        identifier = row.id
    extractor = AsyncMock(side_effect=AssertionError("forgotten source must not be extracted"))
    assert await pipeline.apply_source({"id": identifier, "user_id": "u1", "project_id": "p1", "lease_token": "valid",
        "source_data": {"kind": "user_run", "source_id": "r1"}}, extractor=extractor)
    extractor.assert_not_awaited()
    async with db() as session:
        assert (await session.get(MemorySourceJob, identifier)).status == "applied"


@pytest.mark.asyncio
async def test_model_steps_revalidate_forgotten_entries_and_do_not_load_legacy_notes(monkeypatch):
    from app.agent.memory import recall
    first = {"id": "m", "revision": 1, "content": "SECRET_OLD_CONSTRAINT", "scope": "project", "kind": "fact", "method": "semantic"}
    revalidate = AsyncMock(side_effect=[[first], []])
    monkeypatch.setattr(recall, "revalidate_memory", revalidate)
    class Empty(BaseModel):
        pass
    class Model:
        def __init__(self):
            self.inputs = []
        def bind_tools(self, _tools):
            return self
        async def ainvoke(self, messages):
            self.inputs.append(messages)
            if len(self.inputs) == 1:
                return AIMessage(content="", tool_calls=[{"id": "step", "name": "noop", "args": {}, "type": "tool_call"}])
            return AIMessage(content='{"summary":"done"}')
    tools = ToolRegistry()
    tools.register(ToolSpec(name="noop", description="test step", args_schema=Empty, handler=AsyncMock(return_value={})))
    model = Model()
    runtime = AgentRuntime(model=model, tools=tools, checkpointer=InMemorySaver())
    result = await runtime.invoke(run_id="child", thread_id="thread", user_id="u1", project_id="p1", goal="continue",
        subtask_scope={"subtask_id": "child"}, memory={"work_notes": {"content": "RAW_LEGACY_NOTE"},
            "memory26": {"mode": "on", "entries": [first], "references": [{"id": "m", "revision": 1}], "items": []}})
    assert len(model.inputs) == 2
    systems = lambda batch: "\n".join(str(m.content) for m in batch if isinstance(m, SystemMessage))
    assert "SECRET_OLD_CONSTRAINT" in systems(model.inputs[0])
    assert "SECRET_OLD_CONSTRAINT" not in systems(model.inputs[1])
    assert "RAW_LEGACY_NOTE" not in systems(model.inputs[0])
    assert result["memory"]["memory26"]["references"] == []


@pytest.mark.asyncio
async def test_subtask_cannot_propose_or_search_project_memory():
    from app.agent.memory.backends import register_memory_tools
    registry = ToolRegistry()
    register_memory_tools(registry, SimpleNamespace())
    for name, args in (("memory_search", {"query": "secret"}), ("memory_suggest", {"content": "fact", "source_quote": "quote"})):
        tool = registry.get(name)
        with pytest.raises(PermissionError):
            await tool.handler(tool.args_schema.model_validate(args), ToolContext(user_id="u", project_id="p", subtask_id="child"))


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,path", [("file_read", "/memories/projects/p1/achievement.md"), ("file_search", "/memories"), ("file_search", "/memories/"), ("file_write", "/memories/projects/p1/achievement.md")])
async def test_restored_memory_file_tool_cache_cannot_reintroduce_forgotten_content(monkeypatch, tool, path):
    from app.agent.memory.runtime import refresh_model_memory
    monkeypatch.setattr("app.agent.memory.recall.revalidate_memory", AsyncMock(return_value=[]))
    cached = ToolMessage(content="FORGOTTEN_TOOL_VALUE", name=tool, tool_call_id="cached",
        additional_kwargs={"receipt": {"status": "ok", "arguments": {"path": path},
            "output": {"references": [{"id": "old", "revision": 1}]}}})
    state = {"thread_data": {"user_id": "u1"}, "control": {"project_id": "p1", "subtask_id": "child"},
        "memory": {"memory26": {"mode": "on", "references": [{"id": "old", "revision": 1}]}}, "messages": [cached]}
    result = await refresh_model_memory(state)
    assert "FORGOTTEN_TOOL_VALUE" not in result["messages"][0].content
    assert result["memory"]["memory26"]["references"] == []
    assert cached.content == "FORGOTTEN_TOOL_VALUE"  # historical source remains intact


@pytest.mark.asyncio
async def test_shadow_recall_does_not_change_model_input_or_retire_legacy_tool_messages(monkeypatch):
    from app.agent.memory.runtime import refresh_model_memory
    monkeypatch.setattr("app.agent.memory.recall.revalidate_memory", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.agent.memory.runtime.record_selection", AsyncMock())
    cached = ToolMessage(content="LEGACY_TOOL_TEXT", name="memory_read", tool_call_id="legacy")
    state = {"thread_data": {"user_id": "u1"}, "control": {"project_id": "p1"},
        "memory": {"work_notes": {"content": "LEGACY_NOTE"}, "memory26": {"mode": "shadow", "references": [], "entries": [{"content": "SHADOW_ONLY"}]}},
        "messages": [cached]}
    refreshed = await refresh_model_memory(state)
    runtime = AgentRuntime(model=SimpleNamespace(), tools=ToolRegistry())
    context = await runtime._context_node(refreshed)
    assert "LEGACY_NOTE" in context["messages"][0].content
    assert "SHADOW_ONLY" not in context["messages"][0].content
    assert refreshed["messages"][0].content == "LEGACY_TOOL_TEXT"
