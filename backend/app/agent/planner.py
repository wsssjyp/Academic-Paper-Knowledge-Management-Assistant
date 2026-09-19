"""Planner role and plan validation."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.agent.llm import JsonLLM, LLMUsage, OpenAIJsonLLM
from app.agent.references import (
    is_step_reference,
    parse_step_reference,
)
from app.agent.router import RouterDecision
from app.agent.tools.base import ToolError
from app.agent.tools.registry import ToolRegistry, tool_registry
from app.prompts.agent import PLANNER_SYSTEM, PLANNER_USER_TEMPLATE


class PlannedStep(BaseModel):
    step_id: str
    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)
    dependencies: list[str] = Field(default_factory=list)
    reason: str = ""


class PlanDraft(BaseModel):
    mode: str
    summary: str = ""
    steps: list[PlannedStep] = Field(default_factory=list)
    expected_outcome: str = ""
    estimated_steps: int = Field(default=1, ge=0)


class PlannerOutcome(BaseModel):
    draft: PlanDraft
    usage: LLMUsage = Field(default_factory=LLMUsage)


class PlanValidationError(ValueError):
    """Raised when a Planner output cannot be safely persisted."""


class AgentPlanner:
    def __init__(
        self,
        llm: JsonLLM | None = None,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.llm = llm or OpenAIJsonLLM()
        self.registry = registry or tool_registry

    async def create_plan(
        self,
        goal: str,
        decision: RouterDecision,
        memory: dict[str, Any] | None = None,
        *,
        feedback: list[dict[str, Any]] | None = None,
        locked_steps: list[str] | None = None,
    ) -> PlannerOutcome:
        if decision.mode.value == "fixed":
            draft = self._fixed_draft(goal, decision)
            self._validate_draft(
                draft,
                decision,
                locked_steps=locked_steps,
            )
            return PlannerOutcome(
                draft=draft,
            )

        try:
            result = await self.llm.complete_json(
                system=PLANNER_SYSTEM,
                user=PLANNER_USER_TEMPLATE.format(
                    goal=goal,
                    mode=decision.mode.value,
                    tools=self._tool_catalog(decision.allowed_tools),
                    memory=memory or {},
                    feedback=feedback or [],
                ),
                temperature=0.1,
            )
            draft = PlanDraft.model_validate(result.data)
            self._validate_draft(
                draft,
                decision,
                locked_steps=locked_steps,
            )
            return PlannerOutcome(draft=draft, usage=result.usage)
        except PlanValidationError:
            raise
        except Exception:
            return PlannerOutcome(
                draft=self._fixed_draft(goal, decision),
            )

    def _fixed_draft(
        self,
        goal: str,
        decision: RouterDecision,
    ) -> PlanDraft:
        tool_name = self._choose_fixed_tool(decision.allowed_tools)
        steps: list[PlannedStep] = []
        if tool_name:
            args = self._fixed_args(tool_name, goal)
            steps.append(
                PlannedStep(
                    step_id="step_1",
                    tool_name=tool_name,
                    args=args,
                    reason="fixed route",
                )
            )
        return PlanDraft(
            mode=decision.mode.value,
            summary="Execute one bounded research step.",
            steps=steps,
            expected_outcome="Evidence-backed response.",
            estimated_steps=len(steps),
        )

    def _choose_fixed_tool(self, allowed_tools: list[str]) -> str | None:
        available = set(allowed_tools)
        for name in (
            "qdrant_hybrid_search",
            "list_papers",
        ):
            if name in available:
                return name
        return next(
            (
                name
                for name in allowed_tools
                if name != "paper_read"
            ),
            None,
        )

    @staticmethod
    def _fixed_args(tool_name: str, goal: str) -> dict[str, Any]:
        if tool_name == "qdrant_hybrid_search":
            return {"query": goal, "k": 5}
        if tool_name == "list_papers":
            return {"limit": 20}
        return {}

    def _validate_draft(
        self,
        draft: PlanDraft,
        decision: RouterDecision,
        *,
        locked_steps: list[str] | None = None,
    ) -> None:
        if draft.mode != decision.mode.value:
            raise PlanValidationError("plan mode does not match router mode")
        if len(draft.steps) > decision.max_steps:
            raise PlanValidationError("plan exceeds router max_steps")
        allowed = set(decision.allowed_tools)
        previous_ids: set[str] = set(locked_steps or [])
        previous_tools: dict[str, str] = {}
        for step in draft.steps:
            if step.tool_name not in allowed:
                raise PlanValidationError(
                    f"tool is not allowed by router: {step.tool_name}"
                )
            validation_args = dict(step.args)
            if step.tool_name == "paper_read":
                paper_id = step.args.get("paper_id")
                if not is_step_reference(paper_id):
                    raise PlanValidationError(
                        "paper_read requires a paper_id reference produced "
                        "by a previous retrieval step"
                    )
                referenced_step_id, _ = parse_step_reference(paper_id)
                if referenced_step_id not in step.dependencies:
                    raise PlanValidationError(
                        "paper_read must depend on the step that produced "
                        "its paper_id"
                    )
                source_tool = previous_tools.get(referenced_step_id)
                if source_tool not in {
                    "list_papers",
                    "qdrant_hybrid_search",
                }:
                    raise PlanValidationError(
                        "paper_read paper_id must come from "
                        "list_papers or qdrant_hybrid_search"
                    )
                validation_args["paper_id"] = "reference-paper"
            try:
                tool = self.registry.get(step.tool_name)
                tool.validate_args(validation_args)
            except (ToolError, ValueError) as exc:
                raise PlanValidationError(
                    f"invalid args for {step.tool_name}: {exc}"
                ) from exc
            if any(dep not in previous_ids for dep in step.dependencies):
                raise PlanValidationError(
                    f"step {step.step_id} has an unknown dependency"
                )
            previous_ids.add(step.step_id)
            previous_tools[step.step_id] = step.tool_name

    def _tool_catalog(self, allowed_tools: list[str]) -> list[dict[str, Any]]:
        allowed = set(allowed_tools)
        return [
            {
                "name": tool.metadata.name,
                "description": tool.metadata.description,
                "parameters_schema": tool.metadata.parameters_schema,
            }
            for tool in self.registry.list()
            if tool.metadata.name in allowed
        ]
