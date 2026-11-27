"""Offline tests for the unified research runtime contract."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, ValidationError

from app.agent.events import InMemoryEventSink
from app.agent.runtime.core import AgentRuntime
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.schemas import RunCreate


class EmptyArgs(BaseModel):
    pass


class ScriptedModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.messages = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.messages.append(messages)
        return self.responses.pop(0)


class StreamingModel(ScriptedModel):
    async def astream(self, messages):
        self.messages.append(messages)
        response = self.responses.pop(0)
        for char in response.content:
            yield AIMessageChunk(content=char, additional_kwargs={"reasoning_content": "PRIVATE"})


def answer(*, evidence_ids=None, summary="研究结果"):
    return {"summary": summary, "claims": [],
            "citations": [{"evidence_id": "ev-1"}],
            "experiments": [{"id": "proposal-1", "title": "检索消融", "objective": "比较检索策略",
                "rationale": "依据论文提出待验证实验", "methods": ["hybrid"],
                "datasets": ["proposed benchmark"], "evaluation": "Recall@5",
                "evidence_ids": ["ev-1"] if evidence_ids is None else evidence_ids}],
            "risks": ["需要验证"], "next_steps": ["准备数据"]}


def runtime_for(responses, *, model_type=ScriptedModel):
    registry = ToolRegistry()

    async def lookup(args, context):
        return {"evidence": [{"id": "ev-1", "type": "paper", "paper_id": "paper-1",
                              "snippet": "A measured retrieval result."}]}

    registry.register(ToolSpec(name="lookup", description="Read evidence", args_schema=EmptyArgs,
                               handler=lookup, idempotent=True))
    sink = InMemoryEventSink()
    runtime = AgentRuntime(model=model_type(responses), tools=registry, events=sink,
                           checkpointer=InMemorySaver())
    return runtime, sink


def lookup_call():
    return AIMessage(content="", tool_calls=[{"name": "lookup", "args": {},
                                             "id": "lookup-1", "type": "tool_call"}])


async def invoke(runtime, **kwargs):
    return await runtime.invoke(run_id="research-run", thread_id="research-thread", user_id="user",
                                goal="比较两个实验方向", project_id="project",
                                research_options=RunCreate(goal="x").research_options.model_dump(), **kwargs)


def test_research_options_have_safe_defaults_and_bounded_top_k():
    request = RunCreate(goal="研究建议")
    assert request.kind == "async"
    assert request.research_options.model_dump() == {
        "allow_external_search": False, "retrieval_top_k": 5,
        "selected_paper_ids": [], "selected_material_ids": [],
    }
    for top_k in (0, 21):
        with pytest.raises(ValidationError):
            RunCreate(goal="x", research_options={"retrieval_top_k": top_k})


@pytest.mark.asyncio
async def test_verified_experiment_survives_checkpoint_reload_with_same_id():
    from app.agent.memory.serialization import serialize_messages

    runtime, _ = runtime_for([lookup_call(), AIMessage(content=json.dumps(answer()))])
    result = await invoke(runtime)
    assert result["validation"]["valid"] is True
    experiment_id = result["final_answer"]["experiments"][0]["id"]
    assert experiment_id
    saved = await runtime.graph.aget_state(runtime._config("research-thread"))
    assert saved.values["final_answer"] == result["final_answer"]
    history = serialize_messages(saved.values["messages"], thread_id="research-thread")
    visible = next(message for message in history if message["id"] == "research-run:answer")
    assert visible["content"] == result["final_answer"]["summary"]
    assert visible["answer"]["experiments"][0]["id"] == experiment_id
    replay = await invoke(runtime)
    assert replay["final_answer"] == result["final_answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence_ids", [["invented-evidence"], []])
async def test_experiment_without_valid_evidence_never_publishes_success(evidence_ids):
    runtime, sink = runtime_for([lookup_call(), *[AIMessage(content=json.dumps(answer(evidence_ids=evidence_ids))) for _ in range(3)]])
    with pytest.raises(ValueError):
        await invoke(runtime)
    assert not any(kind == "run.completed" for kind, _ in sink.events)


@pytest.mark.asyncio
async def test_malformed_research_answer_fails_instead_of_saving_json_as_summary():
    runtime, sink = runtime_for([AIMessage(content='{"summary": "unfinished') for _ in range(3)])
    with pytest.raises(ValueError):
        await invoke(runtime)
    assert not any(kind == "run.completed" for kind, _ in sink.events)


@pytest.mark.asyncio
async def test_stream_emits_only_summary_with_generation_and_contiguous_offsets():
    summary = '实时研究\n含引号 " 和反斜杠 \\😀'
    runtime, sink = runtime_for([AIMessage(content=json.dumps({"summary": summary,
        "thinking": "PRIVATE", "claims": [], "citations": []}, ensure_ascii=True))], model_type=StreamingModel)
    result = await invoke(runtime)
    started = [payload for kind, payload in sink.events if kind == "answer.started"]
    deltas = [payload for kind, payload in sink.events if kind == "answer.delta"]
    assert len(started) == 1
    generation = started[0]["generation_id"]
    assert started[0]["message_id"]
    offset = 0
    for delta in deltas:
        assert delta["generation_id"] == generation
        assert delta["message_id"] == started[0]["message_id"]
        assert delta["offset"] == offset
        offset += len(delta.get("text", delta.get("delta", "")))
    assert "".join(delta.get("text", delta.get("delta", "")) for delta in deltas) == summary
    assert result["final_answer"]["summary"] == summary


@pytest.mark.asyncio
async def test_invalid_stream_aborts_generation_and_does_not_complete():
    runtime, sink = runtime_for([AIMessage(content='{"summary":"visible", "claims":INVALID}') for _ in range(3)],
                                model_type=StreamingModel)
    with pytest.raises(ValueError):
        await invoke(runtime)
    started = next(payload for kind, payload in sink.events if kind == "answer.started")
    aborted = next(payload for kind, payload in sink.events if kind == "answer.aborted")
    assert aborted["generation_id"] == started["generation_id"]
    assert aborted["message_id"] == started["message_id"]
    assert aborted["offset"] == len("visible")
    assert not any(kind == "run.completed" for kind, _ in sink.events)


@pytest.mark.parametrize("read_only_scope", [False, True])
def test_external_search_visibility_is_enforced_for_root_and_child(read_only_scope):
    runtime, _ = runtime_for([])

    async def external(args, context):
        pytest.fail("Visibility check must not execute an external search")

    runtime.tools.register(ToolSpec(name="external_paper_search", description="External search",
        args_schema=EmptyArgs, handler=external, remote=True))
    control = {"mode": "normal", "intent": "search", "read_only_scope": read_only_scope}
    assert "external_paper_search" not in runtime._allowed_tools(control)
    control["research_options"] = {"allow_external_search": False}
    assert "external_paper_search" not in runtime._allowed_tools(control)
    control["research_options"] = {"allow_external_search": True}
    assert "external_paper_search" in runtime._allowed_tools(control)


@pytest.mark.asyncio
async def test_selected_references_are_in_trusted_model_context_and_tool_context():
    options = {"allow_external_search": False, "retrieval_top_k": 7,
               "selected_paper_ids": ["chosen-paper"], "selected_material_ids": ["chosen-material"]}
    runtime, _ = runtime_for([lookup_call(), AIMessage(content=json.dumps(answer()))])
    received = []

    async def lookup(args, context):
        received.append(context.research_options)
        return {"evidence": [{"id": "ev-1", "type": "paper", "paper_id": "chosen-paper"}]}

    runtime.tools.get("lookup").handler = lookup
    await runtime.invoke(run_id="selected-run", thread_id="selected-thread", user_id="user",
        goal="结合所选材料提出实验方向", project_id="project", research_options=options)
    assert received == [options]
    system_context = "\n".join(str(message.content) for message in runtime.model.messages[0]
                               if message.type == "system")
    assert "chosen-paper" in system_context
    assert "chosen-material" in system_context


@pytest.mark.asyncio
async def test_subagent_inherits_research_restrictions(monkeypatch):
    from app.agent.subagents import executor

    options = {"allow_external_search": False, "retrieval_top_k": 3,
               "selected_paper_ids": ["selected"], "selected_material_ids": []}
    captured = {}

    class ChildRuntime:
        def __init__(self, **kwargs):
            pass

        async def invoke(self, **kwargs):
            captured.update(kwargs)
            return {"control": {"status": "completed"}, "final_answer": {"summary": "child"}}

    parent, _ = runtime_for([])
    monkeypatch.setattr(executor, "AgentRuntime", ChildRuntime)
    await executor.SubagentExecutor(parent).run(executor.SubagentArgs(goal="bounded task"),
        ToolContext(run_id="parent", root_run_id="parent", thread_id="thread", user_id="user",
                    tool_call_id="child-call", project_id="project", research_options=options))
    assert captured["research_options"] == options
    assert captured["read_only_scope"] is True
    assert captured["project_id"] == "project"


@pytest.mark.asyncio
async def test_workspace_request_disabled_is_explicit_and_child_is_rejected(monkeypatch):
    from app.agent.tools.workspace_request import WorkspaceTaskArgs, request_workspace_task
    from app.config import settings

    monkeypatch.setattr(settings, "sandbox_enabled", False)
    args = WorkspaceTaskArgs(task_type="writing", target_path="main.tex", entire_file=True)
    context = ToolContext(run_id="run", user_id="user", project_id="project")
    result = await request_workspace_task(args, context)
    assert result["status"] == "unavailable"
    assert result["message"]
    assert "runtime_updates" not in result
    with pytest.raises(PermissionError):
        await request_workspace_task(args, context.model_copy(update={"read_only_scope": True}))


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"task_type": "writing"},
                                {"task_type": "writing", "target_path": "main.tex"}])
async def test_workspace_request_missing_scope_interrupts_original_run(monkeypatch, args):
    from app.agent.tools.workspace_request import register_workspace_request_tool
    from app.config import settings

    monkeypatch.setattr(settings, "sandbox_enabled", True)
    runtime, _ = runtime_for([AIMessage(content="", tool_calls=[{
        "name": "request_workspace_task", "args": args, "id": "request-scope", "type": "tool_call"}])])
    register_workspace_request_tool(runtime.tools)
    paused = await invoke(runtime)
    request = paused["__interrupt__"][0].value
    assert request["type"] == "information_request"
    assert request["run_id"] == "research-run"
    assert paused["control"].get("task_authorized") is not True


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True])
async def test_workspace_authorization_binds_same_run_before_opening_execution(monkeypatch, approved):
    from app import db
    from app.agent.skills.workspace import workspace_skill_service
    from app.agent.tools.workspace_request import register_workspace_request_tool
    from app.config import settings
    from app.repositories.conversation import conversation_repository
    from app.workspaces import service

    monkeypatch.setattr(settings, "sandbox_enabled", True)
    scope = {"task_type": "writing", "target_path": "main.tex", "target_range": {"start": 1, "end": 3},
             "attachment_ids": [], "skill_versions": [], "base_version_id": "base-v1"}
    authorization = {"status": "pending", "scope": scope, "base_version_id": "base-v1"}
    row = SimpleNamespace(user_id="user", status="running", input_json={"project_id": "project"}, state_json={})

    @asynccontextmanager
    async def no_lock(*args):
        yield object()

    async def get_row(*args, **kwargs):
        return row

    async def update_row(*args, **kwargs):
        row.state_json = kwargs["state"]
        return row

    async def get_authorization(*args, **kwargs):
        return authorization

    async def pin_versions(*args, **kwargs):
        return []

    monkeypatch.setattr(db, "session_scope", no_lock)
    monkeypatch.setattr(service, "user_execution_lock", no_lock)
    monkeypatch.setattr(conversation_repository, "get_run_for_update", get_row)
    monkeypatch.setattr(conversation_repository, "update_run", update_row)
    monkeypatch.setattr(service.workspace_service, "get_task_authorization", get_authorization)
    monkeypatch.setattr(workspace_skill_service, "pin_project_versions", pin_versions)
    monkeypatch.setattr(workspace_skill_service, "resolve_pinned", pin_versions)
    runtime, sink = runtime_for([AIMessage(content="", tool_calls=[{
        "name": "request_workspace_task", "args": {"task_type": "writing", "target_path": "main.tex",
        "target_range": {"start": 1, "end": 3}}, "id": "request-writing", "type": "tool_call"}]),
        AIMessage(content='{"summary":"任务已授权，可以按范围继续。","claims":[],"citations":[]}')])
    register_workspace_request_tool(runtime.tools)

    async def no_execution(args, context):
        pytest.fail("Approval is not itself permission to execute a synthetic command")

    runtime.tools.register(ToolSpec(name="test_workspace_write", description="Protected workspace write",
        args_schema=EmptyArgs, handler=no_execution, tags=("workspace",), read_only=False))
    paused = await invoke(runtime)
    request = paused["__interrupt__"][0].value
    assert request["type"] == "workspace_authorization"
    assert request["run_id"] == "research-run"
    assert request["project_id"] == "project"
    assert request["target_range"] == {"start": 1, "end": 3}
    assert request["base_version_id"] == "base-v1"
    assert "test_workspace_write" not in runtime._allowed_tools(paused["control"])
    authorization["status"] = "approved" if approved else "rejected"
    resumed = await runtime.resume(run_id="research-run",
        resume={"type": "workspace_authorization", "approved": approved})
    assert resumed["control"]["run_id"] == "research-run"
    assert resumed["control"]["task_authorized"] is approved
    if approved:
        assert "test_workspace_write" in runtime._allowed_tools(resumed["control"])
        assert resumed["control"]["target_path"] == "main.tex"
        assert resumed["control"]["target_range"] == {"start": 1, "end": 3}
    else:
        assert "test_workspace_write" not in runtime._allowed_tools(resumed["control"])
        assert "拒绝" in resumed["final_answer"]["summary"]
    assert not any(kind.startswith("sandbox.") for kind, _ in sink.events)


def test_unvalidated_research_message_is_not_exposed_as_history():
    from app.agent.memory.serialization import serialize_messages
    draft = AIMessage(id="draft", content='{"summary":"not yet validated"}',
        additional_kwargs={"answer_pending_validation": True})
    legacy = AIMessage(id="old", content="existing conversation text")
    assert serialize_messages([draft, legacy], thread_id="t") == [
        {"id": "old", "thread_id": "t", "role": "assistant", "content": "existing conversation text",
         "metadata": {}, "created_at": None}]


@pytest.mark.asyncio
async def test_latest_history_page_preserves_snapshot_and_pages_backwards(monkeypatch):
    from unittest.mock import AsyncMock
    from langchain_core.messages import HumanMessage
    from app.agent.memory.history import HistoryReader
    reader = HistoryReader(InMemorySaver())
    snapshot = SimpleNamespace(config={"configurable": {"checkpoint_id": "snapshot"}}, created_at=None,
        values={"messages": [HumanMessage(id=f"m{i}", content=str(i)) for i in range(7)]})
    monkeypatch.setattr(reader, "_read_snapshot", AsyncMock(return_value=snapshot))
    newest = await reader.page("t", latest=True, limit=3)
    assert [m["id"] for m in newest["messages"]] == ["m4", "m5", "m6"]
    older = await reader.page("t", cursor=newest["next_cursor"], limit=3)
    assert [m["id"] for m in older["messages"]] == ["m1", "m2", "m3"]
    oldest = await reader.page("t", cursor=older["next_cursor"], limit=3)
    assert [m["id"] for m in oldest["messages"]] == ["m0"]
    assert oldest["next_cursor"] is None
    assert {newest["checkpoint_id"], older["checkpoint_id"], oldest["checkpoint_id"]} == {"snapshot"}


@pytest.mark.asyncio
async def test_followup_reuses_validated_evidence_and_preserves_the_original_card():
    first, second = answer(), answer(summary="调整为低显存实验")
    second["experiments"][0]["objective"] = "限制显存预算再比较"
    runtime, _ = runtime_for([lookup_call(), AIMessage(content=json.dumps(first)),
        AIMessage(content=json.dumps(second))])
    original = await invoke(runtime)
    original_card = dict(original["final_answer"]["experiments"][0])
    changed = await runtime.invoke(run_id="follow-up", thread_id="research-thread", user_id="user", project_id="project",
        goal="把第一个方案改成低显存版本，不重新检索", research_options={"allow_external_search": False})
    assert changed["validation"]["valid"]
    assert changed["final_answer"]["experiments"][0]["objective"] == "限制显存预算再比较"
    assert changed["final_answer"]["experiments"][0]["id"] != original_card["id"]
    old_message = next(m for m in changed["messages"] if m.id == "research-run:answer")
    assert old_message.additional_kwargs["answer"]["experiments"][0] == original_card
    assert not changed["receipts"]


@pytest.mark.asyncio
async def test_real_openai_sdk_stream_keeps_json_mode_with_non_strict_tools():
    """Exercise the SDK path that rejects top-level auto-parsed response_format."""
    import httpx
    from langchain_openai import ChatOpenAI
    requests = []
    async def handle(request):
        requests.append(json.loads(request.content))
        payload = {"id": "local-sdk-stream", "model": "test-model", "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content":
                json.dumps({"summary": "SDK stream works", "claims": [], "citations": []})}, "finish_reason": None}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        model = ChatOpenAI(model="test-model", api_key="sk-test-only", base_url="https://test.invalid/v1",
            http_async_client=client, max_retries=0)
        runtime, _ = runtime_for([])
        runtime.model = model
        result = await invoke(runtime)
    assert result["final_answer"]["summary"] == "SDK stream works"
    assert requests[0]["response_format"] == {"type": "json_object"}
    assert requests[0]["tools"]
