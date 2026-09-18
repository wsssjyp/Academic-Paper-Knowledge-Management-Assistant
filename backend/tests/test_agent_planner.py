import pytest

from app.agent.llm import LLMResult
from app.agent.planner import AgentPlanner, PlanValidationError
from app.agent.router import AgentMode, RouterDecision
from app.agent.tools.qdrant_search import QdrantHybridSearchTool
from app.agent.tools.registry import ToolRegistry


class StaticPlannerLLM:
    def __init__(self, payload):
        self.payload = payload

    async def complete_json(self, **kwargs):
        return LLMResult(data=self.payload)


class FakeVectorStore:
    def hybrid_search(self, query: str, k: int):
        return []


@pytest.fixture
def planner_registry():
    return ToolRegistry([QdrantHybridSearchTool(FakeVectorStore())])


@pytest.mark.asyncio
async def test_planner_validates_registered_tool_and_args(planner_registry):
    planner = AgentPlanner(
        StaticPlannerLLM(
            {
                "mode": "plan_execute",
                "summary": "Retrieve papers",
                "steps": [
                    {
                        "step_id": "step_1",
                        "tool_name": "qdrant_hybrid_search",
                        "args": {"query": "hybrid retrieval", "k": 3},
                        "dependencies": [],
                        "reason": "find candidates",
                    }
                ],
                "expected_outcome": "candidate papers",
                "estimated_steps": 1,
            }
        ),
        planner_registry,
    )
    decision = RouterDecision(
        mode=AgentMode.PLAN_EXECUTE,
        allowed_tools=["qdrant_hybrid_search"],
        max_steps=2,
    )

    outcome = await planner.create_plan("Find papers", decision)

    assert outcome.draft.steps[0].tool_name == "qdrant_hybrid_search"


@pytest.mark.asyncio
async def test_planner_rejects_unknown_tool_and_invalid_args(planner_registry):
    decision = RouterDecision(
        mode=AgentMode.PLAN_EXECUTE,
        allowed_tools=["qdrant_hybrid_search"],
        max_steps=2,
    )
    unknown = AgentPlanner(
        StaticPlannerLLM(
            {
                "mode": "plan_execute",
                "steps": [
                    {
                        "step_id": "step_1",
                        "tool_name": "unknown_tool",
                        "args": {},
                    }
                ],
            }
        ),
        planner_registry,
    )
    invalid_args = AgentPlanner(
        StaticPlannerLLM(
            {
                "mode": "plan_execute",
                "steps": [
                    {
                        "step_id": "step_1",
                        "tool_name": "qdrant_hybrid_search",
                        "args": {},
                    }
                ],
            }
        ),
        planner_registry,
    )

    with pytest.raises(PlanValidationError):
        await unknown.create_plan("Find papers", decision)
    with pytest.raises(PlanValidationError):
        await invalid_args.create_plan("Find papers", decision)


@pytest.mark.asyncio
async def test_fixed_planner_builds_one_bounded_step(planner_registry):
    planner = AgentPlanner(StaticPlannerLLM({}), planner_registry)
    decision = RouterDecision(
        mode=AgentMode.FIXED,
        allowed_tools=["qdrant_hybrid_search"],
        max_steps=1,
    )

    outcome = await planner.create_plan("Find hybrid retrieval", decision)

    assert outcome.draft.mode == "fixed"
    assert len(outcome.draft.steps) == 1
    assert outcome.draft.steps[0].args["query"] == "Find hybrid retrieval"
