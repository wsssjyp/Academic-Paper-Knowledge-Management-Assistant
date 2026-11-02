"""Regression boundaries for dynamic observations and explicit budget failures."""
import pytest
from pydantic import BaseModel

from app.agent.governance import Governance, RunBudget
from app.agent.tools.capabilities import ToolContext, ToolSpec
from app.reliability.errors import classify


class Empty(BaseModel):
    pass


@pytest.mark.asyncio
async def test_fresh_idempotent_observation_does_not_reuse_a_running_snapshot():
    states = iter(["running", "completed"])

    async def observe(args, context):
        return {"status": next(states)}

    spec = ToolSpec(name="wait_subagents", description="live state", args_schema=Empty,
                    handler=observe, idempotent=True, cache_results=False)
    governance = Governance()
    first = await governance.execute(spec, {}, ToolContext(tool_call_id="a"))
    second = await governance.execute(spec, {}, ToolContext(tool_call_id="b"))
    assert first.output["status"] == "running"
    assert second.output["status"] == "completed"
    assert first.id != second.id


@pytest.mark.parametrize("dimension", ["steps", "iterations", "tool_calls", "tokens", "cost", "time_ms"])
def test_budget_limits_have_safe_structured_errors(dimension):
    import time
    budget = RunBudget()
    if dimension == "time_ms":
        budget.started_at = time.monotonic() - budget.max_time_ms / 1000 - 1
    else:
        setattr(budget, dimension, getattr(budget, "max_" + dimension) + 1)
    with pytest.raises(RuntimeError) as error:
        budget.check()
    detail = classify(error.value)
    assert detail.code == dimension + "_budget_exhausted"
    assert detail.next_action == "stop" and not detail.retryable
    assert detail.budget["dimension"] == dimension
    assert detail.budget["used"] > detail.budget["limit"]
    assert "预算" in detail.message


@pytest.mark.asyncio
async def test_specialist_bad_writer_handoff_is_corrected_inside_child_graph(monkeypatch):
    import json
    from langchain_core.messages import AIMessage
    from test_phase25_runtime import setup, handoff, tool
    from app.agent.skills.managed import pin_skills

    invalid = handoff("writer")
    invalid["deliverables"][0]["kind"] = "report"
    runtime, _, _, sink = setup([
        tool("read_subagent_skill", {"name": "academic-writing"}),
        AIMessage(content=json.dumps(invalid)), AIMessage(content=json.dumps(handoff("writer")))])
    result = await runtime.invoke(run_id="child", root_run_id="parent", thread_id="child-thread",
        user_id="user", project_id="project", goal="给出正文候选", read_only_scope=True,
        subtask_scope={"subtask_id": "child", "specialist_role": "writer",
            "skill_pins": pin_skills("writer", ["academic-writing"]),
            "output_dir": "/tasks/parent/child/output"})
    assert result["final_answer"]["handoff"]["deliverables"][0]["kind"] == "candidate"
    assert result["control"]["handoff_corrections"] == 1
    assert any(name == "answer.aborted" and payload.get("reason") == "invalid_handoff"
               for name, payload in sink.events)


@pytest.mark.asyncio
async def test_last_invalid_handoff_is_still_accounted():
    import json
    from langchain_core.messages import AIMessage
    from test_phase25_runtime import setup, handoff
    from app.agent.skills.managed import pin_skills
    invalid = handoff("writer")
    invalid["deliverables"][0]["kind"] = "report"
    response = lambda: AIMessage(content=json.dumps(invalid), usage_metadata={
        "input_tokens": 90, "output_tokens": 10, "total_tokens": 100})
    runtime, _, _, sink = setup([response(), response(), response()])
    with pytest.raises(ValueError, match="correction limit"):
        await runtime.invoke(run_id="child", root_run_id="parent", thread_id="child-thread", user_id="user",
            project_id="project", goal="candidate", read_only_scope=True,
            subtask_scope={"subtask_id": "child", "specialist_role": "writer",
                "skill_pins": pin_skills("writer", ["academic-writing"]), "output_dir": "/tasks/parent/child/output"})
    assert runtime._governance_by_run["child"].budget.tokens == 300
    assert len([x for x in sink.events if x[0] == "context.usage"]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("local_deadline", [True, False])
async def test_auxiliary_deadline_distinguishes_provider_timeout(local_deadline):
    import asyncio
    from langchain_core.messages import HumanMessage
    from app.agent.context.integration import BudgetedContextModel
    from app.reliability.errors import BudgetExceeded
    class Model:
        async def ainvoke(self, messages):
            if local_deadline:
                await asyncio.sleep(1)
            raise TimeoutError("provider timeout")
    guarded = BudgetedContextModel(Model(), Governance(budget=RunBudget(max_time_ms=20)))
    with pytest.raises(BudgetExceeded if local_deadline else TimeoutError) as error:
        await guarded.ainvoke([HumanMessage(content="query")])
    assert classify(error.value).code == ("time_ms_budget_exhausted" if local_deadline else "timeout")
