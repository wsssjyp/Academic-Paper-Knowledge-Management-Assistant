"""Conservative Router role for the autonomous Agent."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.agent.llm import JsonLLM, LLMUsage, OpenAIJsonLLM
from app.agent.tools.base import ToolRiskLevel
from app.agent.tools.registry import ToolRegistry, tool_registry
from app.prompts.agent import ROUTER_SYSTEM, ROUTER_USER_TEMPLATE


class AgentMode(StrEnum):
    FIXED = "fixed"
    REACT = "react"
    PLAN_EXECUTE = "plan_execute"
    NEEDS_CLARIFICATION = "needs_clarification"


class AgentComplexity(StrEnum):
    SIMPLE = "simple"
    NORMAL = "normal"
    COMPLEX = "complex"


class RouterDecision(BaseModel):
    mode: AgentMode
    complexity: AgentComplexity = AgentComplexity.SIMPLE
    reason: str = ""
    max_steps: int = Field(default=3, ge=1, le=20)
    allowed_tools: list[str] = Field(default_factory=list)


class RouterOutcome(BaseModel):
    decision: RouterDecision
    usage: LLMUsage = Field(default_factory=LLMUsage)


class AgentRouter:
    """Ask a lightweight LLM for a route and fail closed to read-only fixed."""

    def __init__(
        self,
        llm: JsonLLM | None = None,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.llm = llm or OpenAIJsonLLM()
        self.registry = registry or tool_registry

    async def route(
        self,
        goal: str,
        memory: dict[str, Any] | None = None,
    ) -> RouterOutcome:
        try:
            result = await self.llm.complete_json(
                system=ROUTER_SYSTEM,
                user=ROUTER_USER_TEMPLATE.format(
                    goal=goal,
                    memory=memory or {},
                    tools=self._tool_catalog(),
                ),
                temperature=0,
            )
            decision = RouterDecision.model_validate(result.data)
            decision = self._sanitize_decision(decision)
            return RouterOutcome(decision=decision, usage=result.usage)
        except Exception:
            return self.fallback()

    def fallback(self) -> RouterOutcome:
        read_only = self._read_only_names()
        return RouterOutcome(
            decision=RouterDecision(
                mode=AgentMode.FIXED,
                complexity=AgentComplexity.SIMPLE,
                reason="router failed; using read-only fixed fallback",
                max_steps=1,
                allowed_tools=read_only,
            )
        )

    def _sanitize_decision(self, decision: RouterDecision) -> RouterDecision:
        names = set(self.registry.names())
        allowed = [
            name
            for name in decision.allowed_tools
            if name in names
        ]
        if not allowed and decision.mode != AgentMode.NEEDS_CLARIFICATION:
            allowed = self._read_only_names()
        return decision.model_copy(update={"allowed_tools": allowed})

    def _read_only_names(self) -> list[str]:
        return [
            tool.metadata.name
            for tool in self.registry.list()
            if tool.metadata.read_only
            and tool.metadata.risk_level != ToolRiskLevel.HIGH
        ]

    def _tool_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.metadata.name,
                "description": tool.metadata.description,
                "read_only": tool.metadata.read_only,
                "risk_level": tool.metadata.risk_level.value,
                "parameters_schema": tool.metadata.parameters_schema,
            }
            for tool in self.registry.list()
        ]
