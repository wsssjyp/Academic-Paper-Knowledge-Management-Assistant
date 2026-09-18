import pytest

from app.agent.llm import LLMResult, LLMUsage
from app.agent.router import (
    AgentComplexity,
    AgentMode,
    AgentRouter,
    RouterDecision,
)


class StaticJSONLLM:
    def __init__(self, payload, error: Exception | None = None):
        self.payload = payload
        self.error = error

    async def complete_json(self, **kwargs):
        if self.error:
            raise self.error
        return LLMResult(data=self.payload, usage=LLMUsage(total_tokens=11))


@pytest.mark.asyncio
async def test_router_parses_decision_and_filters_unknown_tools():
    router = AgentRouter(
        StaticJSONLLM(
            {
                "mode": "plan_execute",
                "complexity": "complex",
                "reason": "multi-step comparison",
                "max_steps": 4,
                "allowed_tools": [
                    "qdrant_hybrid_search",
                    "not_registered",
                ],
            }
        )
    )

    outcome = await router.route("Compare retrieval methods")

    assert outcome.decision.mode == AgentMode.PLAN_EXECUTE
    assert outcome.decision.complexity == AgentComplexity.COMPLEX
    assert outcome.decision.allowed_tools == ["qdrant_hybrid_search"]
    assert outcome.usage.total_tokens == 11


@pytest.mark.asyncio
async def test_router_falls_back_to_read_only_fixed_mode():
    router = AgentRouter(StaticJSONLLM({}, error=ValueError("bad route")))

    outcome = await router.route("A vague question")

    assert outcome.decision.mode == AgentMode.FIXED
    assert outcome.decision.max_steps == 1
    assert "create_graph_relation" not in outcome.decision.allowed_tools
    assert "qdrant_hybrid_search" in outcome.decision.allowed_tools
