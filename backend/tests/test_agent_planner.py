import pytest

from app.agent.llm import LLMResult
from app.agent.planner import AgentPlanner, PlanValidationError
from app.agent.references import StepReferenceError, resolve_arguments
from app.agent.router import AgentMode, RouterDecision
from app.agent.tools.base import ToolValidationError
from app.agent.tools.paper_read import PaperReadTool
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
def planner_registry(tmp_path):
    return ToolRegistry(
        [
            QdrantHybridSearchTool(FakeVectorStore()),
            PaperReadTool(tmp_path),
        ]
    )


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


@pytest.mark.asyncio
async def test_fixed_planner_never_uses_goal_as_paper_id(tmp_path):
    registry = ToolRegistry([PaperReadTool(tmp_path)])
    planner = AgentPlanner(StaticPlannerLLM({}), registry)
    decision = RouterDecision(
        mode=AgentMode.FIXED,
        allowed_tools=["paper_read"],
        max_steps=1,
    )

    outcome = await planner.create_plan("Explain the user's research goal", decision)

    assert outcome.draft.steps == []


@pytest.mark.asyncio
async def test_planner_requires_paper_read_to_reference_retrieval(
    planner_registry,
):
    decision = RouterDecision(
        mode=AgentMode.PLAN_EXECUTE,
        allowed_tools=["qdrant_hybrid_search", "paper_read"],
        max_steps=3,
    )
    missing_dependency = AgentPlanner(
        StaticPlannerLLM(
            {
                "mode": "plan_execute",
                "steps": [
                    {
                        "step_id": "step_1",
                        "tool_name": "paper_read",
                        "args": {"paper_id": "explain the research goal"},
                        "dependencies": [],
                    }
                ],
            }
        ),
        planner_registry,
    )
    valid_reference = AgentPlanner(
        StaticPlannerLLM(
            {
                "mode": "plan_execute",
                "steps": [
                    {
                        "step_id": "step_1",
                        "tool_name": "qdrant_hybrid_search",
                        "args": {"query": "retrieval", "k": 3},
                    },
                    {
                        "step_id": "step_2",
                        "tool_name": "paper_read",
                        "args": {
                            "paper_id": "$steps.step_1.results[0].paper_id"
                        },
                        "dependencies": ["step_1"],
                    },
                ],
            }
        ),
        planner_registry,
    )

    with pytest.raises(PlanValidationError):
        await missing_dependency.create_plan("Find papers", decision)

    outcome = await valid_reference.create_plan("Find papers", decision)
    assert outcome.draft.steps[1].args["paper_id"] == (
        "$steps.step_1.results[0].paper_id"
    )


def test_step_reference_resolution():
    resolved = resolve_arguments(
        {
            "paper_id": "$steps.step_1.results[0].paper_id",
            "page": 2,
        },
        {
            "step_1": {
                "results": [{"paper_id": "1706.03762"}],
            }
        },
    )

    assert resolved == {"paper_id": "1706.03762", "page": 2}
    with pytest.raises(StepReferenceError):
        resolve_arguments(
            {"paper_id": "$steps.missing.results[0].paper_id"},
            {},
        )


def test_paper_read_rejects_explanatory_text_as_paper_id(tmp_path):
    tool = PaperReadTool(tmp_path)

    with pytest.raises(ToolValidationError):
        tool.validate_args(
            {"paper_id": "Explain the user's research goal"}
        )
