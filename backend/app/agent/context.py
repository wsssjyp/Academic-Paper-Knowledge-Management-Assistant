"""Build bounded JSON context for Agent LLM calls."""

from __future__ import annotations

import json
from typing import Any

from app.config import settings
from app.models.agent import (
    EvidenceRecord,
    PlanRecord,
    StepRecord,
)


class AgentContextBuilder:
    def __init__(self, char_budget: int | None = None) -> None:
        self.char_budget = max(
            1000,
            char_budget
            if char_budget is not None
            else settings.agent_context_char_budget,
        )

    def build(
        self,
        *,
        goal: str,
        mode: str,
        memory: dict[str, Any],
        plan: PlanRecord | None,
        step: StepRecord | None,
        allowed_tools: list[str],
        evidence: list[EvidenceRecord],
        tool_results: list[dict[str, Any]],
        validator_feedback: list[dict[str, Any]] | None = None,
        remaining_budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        evidence_payload = self._prune_evidence(evidence)
        return {
            "goal": goal,
            "mode": mode,
            "memory": memory,
            "plan": self._plan_payload(plan),
            "current_step": self._step_payload(step),
            "allowed_tools": list(allowed_tools),
            "evidence": evidence_payload,
            "tool_results": tool_results,
            "validator_feedback": validator_feedback or [],
            "remaining_budget": remaining_budget or {},
        }

    def _prune_evidence(
        self,
        evidence: list[EvidenceRecord],
    ) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        used = 0
        for item in evidence:
            excerpt = item.excerpt.strip()
            remaining = self.char_budget - used
            if remaining <= 0:
                break
            excerpt = excerpt[:remaining]
            output.append(
                {
                    "evidence_id": item.id,
                    "source_type": item.source_type,
                    "paper_id": item.paper_id,
                    "chunk_id": item.chunk_id,
                    "page": item.page,
                    "excerpt": excerpt,
                    "score": item.score,
                    "graph_path": item.graph_path,
                }
            )
            used += len(excerpt)
        return output

    @staticmethod
    def _plan_payload(plan: PlanRecord | None) -> dict[str, Any] | None:
        if plan is None:
            return None
        return {
            "plan_id": plan.id,
            "version": plan.version,
            "mode": plan.mode,
            "summary": plan.summary,
            "expected_outcome": plan.expected_outcome,
            "estimated_steps": plan.estimated_steps,
        }

    @staticmethod
    def _step_payload(step: StepRecord | None) -> dict[str, Any] | None:
        if step is None:
            return None
        return {
            "step_id": step.id,
            "action_id": step.action_id,
            "tool_name": step.tool_name,
            "args": step.args_json,
            "status": step.status.value,
        }


def compact_json(value: Any, limit: int = 12000) -> str:
    """Serialize context for prompts without unbounded output."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return text[:limit]
