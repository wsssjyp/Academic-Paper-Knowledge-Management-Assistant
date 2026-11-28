"""Offline integration of actual graphs, persistent dispatch API and specialist skills.

Only the queue storage and model are explicit doubles; no application services or
sandbox instances are created by these tests.
"""
from copy import deepcopy
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from app.agent.events import InMemoryEventSink
from app.agent.runtime.core import AgentRuntime
from app.agent.skills.managed import pin_skills
from app.agent.subagents.durable import DurableSubtaskScheduler
from app.agent.subagents.executor import SubagentArgs, SubagentExecutor, register_subagent_tool
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec


class EmptyArgs(BaseModel):
    pass


class ScriptedModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if not self.responses:
            raise AssertionError("Runtime requested an unexpected model turn")
        step = self.responses.pop(0)
        return await step() if callable(step) else step


class MemoryQueueRepository:
    """Deliberately injected queue storage; lifecycle orchestration is production code."""
    def __init__(self):
        self.rows = {}

    async def create(self, record):
        self.rows.setdefault(record["id"], deepcopy(record))
        return deepcopy(self.rows[record["id"]])

    async def list(self, parent_id):
        return [deepcopy(row) for row in self.rows.values() if row["parent_run_id"] == parent_id]

    async def candidates(self):
        return [key for key, row in self.rows.items() if row["status"] == "queued"]

    async def claim(self, task_id):
        row = self.rows[task_id]
        if row["status"] != "queued":
            return None
        row.update(status="running", lease_token="test-lease", attempts=1)
        return deepcopy(row)

    async def heartbeat(self, task_id, token):
        row = self.rows[task_id]
        return row["status"] == "running" and row.get("lease_token") == token

    async def finish(self, task_id, token, status, result):
        if not await self.heartbeat(task_id, token):
            return False
        self.rows[task_id].update(status=status, result=deepcopy(result))
        return True

    async def cancel(self, parent_id, task_id=None):
        for row in self.rows.values():
            if (row["parent_run_id"] == parent_id and (task_id is None or row["id"] == task_id)
                    and row["status"] in {"queued", "running"}):
                row["status"] = "cancelled"

    async def review(self, parent_id, task_id, decision, reason, tool_call_id):
        row = self.rows[task_id]
        assert row["parent_run_id"] == parent_id and row["status"] == "completed"
        row["result"]["review"] = {"status": decision, "reason": reason, "tool_call_id": tool_call_id}
        return deepcopy(row)


def tool(name, args=None, call_id=None):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {},
        "id": call_id or name + "-call", "type": "tool_call"}])


def handoff(role="researcher", evidence_ids=None):
    return {"summary": "已完成局部任务", "status": "ready", "deliverables": [
        {"title": "结果", "kind": "candidate" if role == "writer" else "report",
         "content": "独立候选正文" if role == "writer" else "依据论文给出结论及局限。", "path": None}],
        "evidence_ids": evidence_ids or [], "gaps": [], "assumptions": []}


def context(**changes):
    return ToolContext(run_id="parent", root_run_id="parent", thread_id="thread", user_id="user",
        project_id="project", tool_call_id="delegate-call", collaboration_policy="specialists-v1",
        delegable_tools=["paper_read", "paper_search", "external_paper_search", "sandbox_execute", "file_write"],
        **changes)


def args(role="researcher", **changes):
    values = {"goal": "完成局部目标", "role": role, "context": "明确的已筛选输入",
        "acceptance_criteria": ["来源可追溯"], "skill_names": [{
            "researcher": "paper-evidence", "writer": "academic-writing", "experimenter": "experiment-design"}[role]]}
    values.update(changes)
    return SubagentArgs(**values)


def setup(responses=(), *, monkeypatch=None):
    registry, sink = ToolRegistry(), InMemoryEventSink()

    async def lookup(arguments, ctx):
        return {"evidence": [{"id": "ev-real", "type": "paper", "paper_id": "paper-1",
            "snippet": "Original measured result.", "page": 2}]}

    for name in ("paper_search", "paper_read", "external_paper_search", "sandbox_execute", "file_write", "workspace_write_candidate"):
        registry.register(ToolSpec(name=name, description=name, args_schema=EmptyArgs, handler=lookup))
    runtime = AgentRuntime(model=ScriptedModel(responses), tools=registry, events=sink,
        checkpointer=InMemorySaver(), specialist_policy=True)
    executor = SubagentExecutor(runtime)
    scheduler = DurableSubtaskScheduler(executor.execute_persisted, repository=MemoryQueueRepository(), emit=sink.emit)
    executor.scheduler = scheduler
    runtime.subtask_scheduler = scheduler
    register_subagent_tool(registry, executor)
    if monkeypatch:
        # Keep actual child graph and fenced checkpoints, replace only DB event transport.
        monkeypatch.setattr("app.agent.subagents.executor.SubtaskEventSink", lambda parent_sink, record: parent_sink)
    return runtime, executor, scheduler, sink


async def invoke(runtime):
    return await runtime.invoke(run_id="parent", thread_id="thread", user_id="user",
        project_id="project", goal="总结内部论文", research_options={"allow_external_search": True})


@pytest.mark.asyncio
async def test_research_wait_checkpoints_budget_and_resumes_without_a_model_turn(monkeypatch):
    from app.config import settings
    from app.services.crosspaper_evidence import INCREMENTAL_V2

    monkeypatch.setattr(settings, "context_management_enabled", False)
    runtime, _, scheduler, sink = setup()
    receipt = {"id": "paper:p01", "chunk_id": "paper:p01", "type": "chunk", "paper_id": "paper",
               "snippet": "Original measured result.",
               "source_type": "crosspaper_evidence", "metadata": {"quotes": ["Original measured result."]}}
    row = {"id": "child", "parent_run_id": "parent", "tool_call_id": "dispatch", "status": "running",
           "payload": {"role": "researcher"}, "checkpoint_ns": "subagent:child",
           "output_dir": "/tasks/parent/child/output",
           "result": {"handoff": handoff(evidence_ids=["paper:p01"]), "evidence": [receipt],
                      "crosspaper_review": {"coverage": [{"need": 1, "fact": "Study outcome", "status": "supported",
                          "sources": [{"paper_id": "paper", "chunk_id": "paper:p01", "quote": "Original measured result."}]}],
                          "stop_reason": "complete"}}}
    scheduler.repository.rows["child"] = row
    rounds = []

    async def wait(parent_id, timeout, task_id, *, until_review):
        assert (parent_id, timeout, task_id, until_review) == ("parent", 30, "child", True)
        checkpoint = await runtime.graph.aget_state(runtime._config("thread"))
        control = checkpoint.values["control"]
        rounds.append(control.get("research_wait_attempt", 0))
        if len(rounds) == 1:
            runtime._governance_by_run.pop("parent")
        else:
            assert checkpoint.values["budget_state"]["tool_calls"] == 2
            row["status"] = "completed"
        return [scheduler.public(row)]

    monkeypatch.setattr(scheduler, "wait", wait)
    plan_call = tool("plan_research_task", {"task_kind": "research", "goal": "Inspect results", "required_roles": ["researcher"]})
    plan_call.tool_calls.extend(tool("paper_read").tool_calls)
    runtime.model.responses = [
        plan_call,
        tool("wait_subagents", {"subtask_id": "child", "timeout_seconds": 3}, call_id="initial-wait"),
        tool("review_subagent", {"subtask_id": "child", "decision": "accepted", "reason": "Found original result"}),
        AIMessage(content=json.dumps({"summary": "The result is documented [paper:p01].",
            "citations": [{"evidence_id": "[paper:p01]"}],
            "claims": [{"text": "The result is documented.", "evidence_ids": ["【paper:p01】"],
                        "evidence_quotes": [{"paper_id": "paper", "chunk_id": "[paper:p01]",
                                             "quote": "Original measured result."}]}]}),
                  tool_calls=tool("paper_read", call_id="stale-after-review").tool_calls),
    ]
    result = await runtime.invoke(run_id="parent", thread_id="thread", user_id="user", project_id="project",
                                  goal="Inspect results", research_options={"selected_paper_ids": ["paper"]},
                                  crosspaper_strategy=INCREMENTAL_V2)
    assert rounds == [0, 1] and runtime.model.calls == 4
    assert result["control"]["crosspaper_answer_only"]
    assert result["final_answer"]["citations"][0]["evidence_id"] == "paper:p01"
    assert any(message.id == "parent:reviewed-paper-quotes" for message in result["context_input"])
    assert any(row["tool_name"] == "paper_read" and row["status"] == "skipped" for row in result["receipts"])
    assert [message.tool_call_id for message in result["messages"] if message.type == "tool"
            and message.name == "wait_subagents"] == ["initial-wait"]
    assert any(payload["tool_call_id"] == "initial-wait:wait:1" for event, payload in sink.events
               if event == "tool.started")


@pytest.mark.asyncio
async def test_full_graph_dispatch_reads_skill_collects_evidence_reviews_and_finishes(monkeypatch):
    runtime, executor, scheduler, sink = setup(monkeypatch=monkeypatch)

    async def execute_child_and_review():
        await scheduler.tick()
        await asyncio.gather(*list(scheduler.tasks.values()))
        row = (await scheduler.list("parent"))[0]
        assert row["status"] == "completed", row
        assert row["review"]["status"] == "pending"
        assert row["result"]["handoff"]["evidence_ids"] == ["ev-real"]
        return tool("review_subagent", {"subtask_id": row["id"], "decision": "accepted", "reason": "已核对来源及结论"})

    runtime.model.responses = [
        tool("plan_research_task", {"task_kind": "research", "goal": "总结内部论文", "required_roles": ["researcher"]}),
        tool("delegate_subagent", args().model_dump()), execute_child_and_review,
        tool("read_subagent_skill", {"name": "paper-evidence"}), tool("paper_search"),
        AIMessage(content=json.dumps(handoff(evidence_ids=["ev-real"]))),
        AIMessage(content=json.dumps({"summary": "已审核的研究结论", "claims": [], "citations": [{"evidence_id": "ev-real"}]})),
    ]
    result = await invoke(runtime)
    assert result["validation"]["valid"]
    assert result["control"]["research_options"]["allow_external_search"] is False
    assert result["final_answer"]["citations"][0]["evidence_id"] == "ev-real"
    assert (await scheduler.list("parent"))[0]["review"]["status"] == "accepted"
    assert not runtime.model.responses
    assert any(name == "run.completed" for name, _ in sink.events)


@pytest.mark.asyncio
async def test_missing_plan_cannot_publish_final_answer():
    runtime, _, _, sink = setup([AIMessage(content='{"summary":"绕过规划"}') for _ in range(5)])
    with pytest.raises(ValueError, match="required specialist reviews"):
        await invoke(runtime)
    assert not any(name == "run.completed" for name, _ in sink.events)


@pytest.mark.asyncio
async def test_missing_required_role_review_cannot_publish_final_answer():
    runtime, _, scheduler, sink = setup([
        tool("plan_research_task", {"task_kind": "research", "goal": "阅读", "required_roles": ["researcher"]}),
        *[AIMessage(content='{"summary":"未经审阅"}') for _ in range(5)],
    ])
    await scheduler.repository.create({"id": "child", "parent_run_id": "parent", "status": "completed",
        "checkpoint_ns": "child", "output_dir": "/tasks/parent/child/output", "payload": {"role": "researcher"},
        "result": {"handoff": handoff()}})
    with pytest.raises(ValueError, match="required specialist reviews"):
        await invoke(runtime)
    assert not any(name == "run.completed" for name, _ in sink.events)


@pytest.mark.asyncio
async def test_writer_candidate_requires_accepted_handoff_before_tool_handler():
    runtime, _, _, _ = setup([tool("workspace_write_candidate", {"content": "未经审核的正文"})])
    with pytest.raises(PermissionError, match="accepted writer handoff"):
        await invoke(runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["paper_search", "external_paper_search", "sandbox_execute"])
async def test_main_runtime_rejects_professional_discovery_or_execution_bypass(name):
    runtime, _, _, _ = setup([tool(name)])
    with pytest.raises(PermissionError, match="allowed execution scope"):
        await invoke(runtime)


@pytest.mark.asyncio
async def test_specialist_dispatch_has_no_external_or_experiment_execution_capabilities():
    runtime, executor, scheduler, _ = setup()
    result = await executor.run(args("experimenter"), context(task_authorized=True))
    row = scheduler.repository.rows[result["subagent"]["id"]]
    assert "sandbox_execute" not in row["payload"]["allowed_tools"]
    assert "external_paper_search" not in row["payload"]["allowed_tools"]
    assert "file_write" not in row["payload"]["allowed_tools"]
    assert "read_subagent_skill" in row["payload"]["allowed_tools"]


@pytest.mark.asyncio
async def test_only_accepted_children_supply_downstream_input():
    _, executor, scheduler, _ = setup()
    dispatched = await executor.run(args(), context())
    identifier = dispatched["subagent"]["id"]
    row = scheduler.repository.rows[identifier]
    row.update(status="completed", result={"handoff": handoff(), "evidence": [{"id": "ev-source", "snippet": "source"}]})
    downstream = args("writer", source_subtask_ids=[identifier])
    downstream_context = context().model_copy(update={"tool_call_id": "next-child"})
    with pytest.raises(ValueError, match="Only accepted"):
        await executor.run(downstream, downstream_context)
    await scheduler.review("parent", identifier, "accepted", "source checked", "review-call")
    result = await executor.run(downstream, downstream_context)
    payload = scheduler.repository.rows[result["subagent"]["id"]]["payload"]
    assert payload["input_evidence"] == [{"id": "ev-source", "snippet": "source"}]
    assert payload["source_handoffs"][0]["subtask_id"] == identifier
    assert payload["source_handoffs"][0]["deliverables"][0]["content"] == handoff()["deliverables"][0]["content"]


@pytest.mark.asyncio
async def test_restored_capability_tampering_is_rejected_before_model():
    runtime, executor, scheduler, _ = setup()
    result = await executor.run(args("experimenter"), context())
    row = deepcopy(scheduler.repository.rows[result["subagent"]["id"]])
    row["payload"]["allowed_tools"].append("sandbox_execute")
    with pytest.raises(PermissionError, match="exceed role policy"):
        await executor.execute_persisted(row)
    assert runtime.model.calls == 0


@pytest.mark.asyncio
async def test_restored_role_tampering_is_rejected_before_model():
    runtime, executor, scheduler, _ = setup()
    result = await executor.run(args(), context())
    row = deepcopy(scheduler.repository.rows[result["subagent"]["id"]])
    row["payload"]["role"] = "writer"
    with pytest.raises(ValueError, match="not allowed for role"):
        await executor.execute_persisted(row)
    assert runtime.model.calls == 0


async def invoke_child(runtime, *, evidence=None):
    return await runtime.invoke(run_id="child", root_run_id="parent", thread_id="child-thread", user_id="user",
        project_id="project", goal="给出实验方案", read_only_scope=True,
        subtask_scope={"subtask_id": "child", "specialist_role": "experimenter",
            "skill_pins": pin_skills("experimenter", ["experiment-design"]),
            "output_dir": "/tasks/parent/child/output", "input_evidence": evidence or []})


@pytest.mark.asyncio
async def test_specialist_cannot_skip_reading_selected_skill():
    runtime, _, _, _ = setup([AIMessage(content=json.dumps(handoff("experimenter")))])
    with pytest.raises(ValueError, match="read selected skill"):
        await invoke_child(runtime)


@pytest.mark.asyncio
async def test_input_evidence_is_available_but_new_evidence_id_cannot_be_fabricated():
    responses = [tool("read_subagent_skill", {"name": "experiment-design"}),
        *[AIMessage(content=json.dumps(handoff("experimenter", ["invented"]))) for _ in range(3)]]
    runtime, _, _, _ = setup(responses)
    with pytest.raises(ValueError, match="correction limit"):
        await invoke_child(runtime, evidence=[{"id": "actual-input", "snippet": "user data"}])


@pytest.mark.asyncio
async def test_input_evidence_can_be_referenced_after_skill_read():
    runtime, _, _, _ = setup([tool("read_subagent_skill", {"name": "experiment-design"}),
        AIMessage(content=json.dumps(handoff("experimenter", ["actual-input"])))])
    result = await invoke_child(runtime, evidence=[{"id": "actual-input", "snippet": "user data"}])
    assert result["validation"]["valid"]
    assert result["final_answer"]["handoff"]["evidence_ids"] == ["actual-input"]


@pytest.mark.asyncio
async def test_skill_tool_requires_child_identity_and_valid_pinned_hash():
    runtime, _, _, _ = setup()
    spec = runtime.tools.get("read_subagent_skill")
    arguments = spec.args_schema(name="paper-evidence")
    with pytest.raises(PermissionError):
        await spec.handler(arguments, context())
    pins = pin_skills("researcher", ["paper-evidence"])
    pins[0]["files"]["SKILL.md"] += "tampered"
    child_context = context(subtask_id="child", specialist_role="researcher", skill_pins=pins)
    with pytest.raises(ValueError, match="hash mismatch"):
        await spec.handler(arguments, child_context)


@pytest.mark.asyncio
async def test_experiment_child_cannot_invoke_registered_shell_tool():
    runtime, _, _, _ = setup([tool("sandbox_execute")])
    with pytest.raises(PermissionError, match="allowed execution scope"):
        await invoke_child(runtime)


@pytest.mark.asyncio
async def test_dispatch_replay_uses_original_snapshot_after_release_change(monkeypatch):
    _, executor, scheduler, _ = setup()
    original = await executor.run(args(), context())
    snapshot = deepcopy(scheduler.repository.rows[original["subagent"]["id"]]["payload"]["skill_pins"])

    def must_not_repin(*unused_args, **unused_kwargs):
        raise AssertionError("Dispatch replay must not read newly deployed skill sources")

    monkeypatch.setattr("app.agent.subagents.executor.pin_skills", must_not_repin)
    replay = await executor.run(args(), context())
    assert replay == original
    assert scheduler.repository.rows[original["subagent"]["id"]]["payload"]["skill_pins"] == snapshot


@pytest.mark.asyncio
async def test_researcher_cannot_submit_ready_without_evidence():
    runtime, _, _, _ = setup([tool("read_subagent_skill", {"name": "paper-evidence"}),
        *[AIMessage(content=json.dumps(handoff())) for _ in range(3)]])
    with pytest.raises(ValueError, match="correction limit"):
        await runtime.invoke(run_id="child", root_run_id="parent", thread_id="child-thread", user_id="user",
            project_id="project", goal="整理论文", read_only_scope=True,
            subtask_scope={"subtask_id": "child", "specialist_role": "researcher",
                "skill_pins": pin_skills("researcher", ["paper-evidence"]),
                "output_dir": "/tasks/parent/child/output"})


@pytest.mark.asyncio
async def test_child_cannot_claim_file_artifact_without_successful_write_receipt():
    value = handoff("experimenter")
    value["deliverables"][0]["path"] = "/tasks/parent/child/output/invented.txt"
    runtime, _, _, _ = setup([tool("read_subagent_skill", {"name": "experiment-design"}),
        AIMessage(content=json.dumps(value))])
    with pytest.raises(ValueError, match="file_write|write receipt|artifact"):
        await invoke_child(runtime)


def test_writing_intent_preserves_exact_source_reads_with_real_contract_visibility():
    from app.mcp_tools.contracts import CONTRACTS
    registry = ToolRegistry()
    async def read(arguments, ctx):
        return {}
    for name in ("paper_read", "read_chunk", "get_chunk_context", "external_paper_search"):
        contract = CONTRACTS[name]
        registry.register(ToolSpec(name=name, description=name, args_schema=contract.args,
            handler=read, remote=True, visibility=contract.visibility, intents=contract.intents))
    runtime = AgentRuntime(model=ScriptedModel([]), tools=registry)
    for scope in ({"specialist_role": "writer"}, {"collaboration_policy": "specialists-v1"}):
        allowed = runtime._allowed_tools({"intent": "write", **scope})
        assert {"paper_read", "read_chunk", "get_chunk_context"} <= allowed
        assert "external_paper_search" not in allowed


@pytest.mark.asyncio
async def test_wait_observation_can_repeat_but_still_exhausts_tool_budget():
    from app.agent.governance import Governance, RunBudget
    calls = []
    async def wait(arguments, ctx):
        calls.append(ctx.tool_call_id)
        return {"subtasks": []}
    spec = ToolSpec(name="wait_subagents", description="bounded wait", args_schema=EmptyArgs, handler=wait)
    governance = Governance(budget=RunBudget(max_tool_calls=3))
    for index in range(3):
        assert (await governance.execute(spec, {}, ToolContext(tool_call_id=str(index)))).status == "ok"
    with pytest.raises(RuntimeError, match="max_tool_calls"):
        await governance.execute(spec, {}, ToolContext(tool_call_id="fourth"))
    assert calls == ["0", "1", "2"]


@pytest.mark.asyncio
async def test_large_child_output_artifacts_belong_to_real_parent_run(monkeypatch):
    from app.agent.governance import Governance
    from app.agent.runtime.core import settings
    monkeypatch.setattr(settings, "agent_context_char_budget", 16_000)
    runtime, _, _, _ = setup()
    captured = {}
    async def persist(**kwargs):
        captured.update(kwargs)
        return {"artifact_id": "artifact", "size_bytes": len(kwargs["content"])}
    async def read(arguments, ctx):
        return {"content": "x" * 6000}
    runtime.tools.register(ToolSpec(name="paper_read", description="read", args_schema=EmptyArgs, handler=read), replace=True)
    monkeypatch.setattr("app.agent.runtime.tool_results.persist_tool_result", persist)
    await runtime._execute_tool_call({"name": "paper_read", "args": {}, "id": "shared-call"},
        {"control": {"run_id": "child", "root_run_id": "parent", "subtask_id": "child", "specialist_role": "writer"},
         "thread_data": {"user_id": "user", "thread_id": "thread"}}, [], [], [], Governance(), decision=None)
    assert captured["run_id"] == "parent"
    assert captured["tool_call_id"] == "child:shared-call"
    assert captured["user_id"] == "user" and captured["thread_id"] == "thread"


@pytest.mark.asyncio
async def test_accepted_patch_cannot_be_saved_as_full_candidate():
    runtime, _, scheduler, _ = setup([tool("workspace_write_candidate", {"content": "--- old\n+++ new"})])
    value = handoff("writer")
    value["deliverables"][0].update(kind="patch", content="--- old\n+++ new")
    await scheduler.repository.create({"id": "child", "parent_run_id": "parent", "status": "completed",
        "checkpoint_ns": "child", "output_dir": "/tasks/parent/child/output", "payload": {"role": "writer"},
        "result": {"handoff": value, "review": {"status": "accepted"}}})
    with pytest.raises(PermissionError, match="accepted writer handoff"):
        await invoke(runtime)


@pytest.mark.asyncio
async def test_completed_output_pagination_and_child_source_scope():
    from app.agent.subagents.executor import OutputReadArgs
    runtime, _, scheduler, _ = setup()
    value = handoff("writer")
    value["deliverables"][0]["content"] = "abcdef"
    await scheduler.repository.create({"id": "writer", "parent_run_id": "parent", "status": "completed",
        "checkpoint_ns": "writer", "output_dir": "/tasks/parent/writer/output", "payload": {"role": "writer"},
        "result": {"handoff": value}})
    read = runtime.tools.get("read_subagent_output").handler
    page = await read(OutputReadArgs(subtask_id="writer", offset=2, limit=2), context())
    assert page["content"] == "cd" and page["next_offset"] == 4 and page["total_chars"] == 6
    child = context().model_copy(update={"run_id": "child", "subtask_id": "child", "source_subtask_ids": ["writer"]})
    with pytest.raises(PermissionError, match="assigned accepted"):
        await read(OutputReadArgs(subtask_id="writer"), child)
    await scheduler.review("parent", "writer", "accepted", "checked", "review")
    assert (await read(OutputReadArgs(subtask_id="writer"), child))["content"] == "abcdef"
    from app.agent.subagents.roles import SubtaskControlError
    with pytest.raises(SubtaskControlError, match="outside this Run"):
        await read(OutputReadArgs(subtask_id="not-in-this-run"), context())
    unassigned = child.model_copy(update={"source_subtask_ids": []})
    with pytest.raises(PermissionError, match="assigned accepted"):
        await read(OutputReadArgs(subtask_id="writer"), unassigned)


@pytest.mark.asyncio
async def test_save_reviewed_candidate_uses_exact_stored_content_and_root_authorization():
    from app.agent.subagents.executor import CandidateSaveArgs
    from app.agent.tools.workspace import CandidateArgs
    runtime, _, scheduler, _ = setup()
    captured = {}
    async def save(arguments, ctx):
        captured.update(arguments.model_dump())
        assert ctx.run_id == "parent" and ctx.task_authorized
        return {"candidate_id": "candidate"}
    runtime.tools.register(ToolSpec(name="workspace_write_candidate", description="save", args_schema=CandidateArgs,
        handler=save, read_only=False, tags=("workspace",)), replace=True)
    await scheduler.repository.create({"id": "writer", "parent_run_id": "parent", "status": "completed",
        "checkpoint_ns": "writer", "output_dir": "/tasks/parent/writer/output", "payload": {"role": "writer"},
        "result": {"handoff": handoff("writer")}})
    args_ = CandidateSaveArgs(subtask_id="writer", path="main.tex")
    handler = runtime.tools.get("save_reviewed_candidate").handler
    with pytest.raises(PermissionError, match="authorization"):
        await handler(args_, context())
    authorized = context(task_authorized=True)
    with pytest.raises(PermissionError, match="accepted writer"):
        await handler(args_, authorized)
    await scheduler.review("parent", "writer", "accepted", "checked", "review")
    assert await handler(args_, authorized) == {"candidate_id": "candidate"}
    assert captured["content"] == handoff("writer")["deliverables"][0]["content"]
    assert captured["path"] == "main.tex"
    child = authorized.model_copy(update={"subtask_id": "child"})
    with pytest.raises(PermissionError, match="Only the main"):
        await handler(args_, child)


@pytest.mark.asyncio
async def test_long_accepted_sources_are_projected_and_available_by_paged_tool():
    _, executor, scheduler, _ = setup()
    value = handoff("writer")
    value["deliverables"][0]["content"] = "long candidate " * 500
    await scheduler.repository.create({"id": "writer", "parent_run_id": "parent", "status": "completed",
        "checkpoint_ns": "writer", "output_dir": "/tasks/parent/writer/output", "payload": {"role": "writer"},
        "result": {"handoff": value, "review": {"status": "accepted"}}})
    dispatched = await executor.run(args("experimenter", source_subtask_ids=["writer"]), context())
    projected = scheduler.repository.rows[dispatched["subagent"]["id"]]["payload"]["source_handoffs"][0]
    assert projected["deliverables"][0]["content"] == ""
    assert projected["deliverables"][0]["total_chars"] == len(value["deliverables"][0]["content"])
    assert projected["deliverables"][0]["read_with"] == "read_subagent_output"
    assert "read_subagent_output" in scheduler.repository.rows[dispatched["subagent"]["id"]]["payload"]["allowed_tools"]
