"""Final Answer, Claim, and Citation structures."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.agent.llm import JsonLLM, LLMResult, LLMUsage, OpenAIJsonLLM
from app.prompts.agent import ANSWER_SYSTEM, ANSWER_USER_TEMPLATE


class Claim(BaseModel):
    claim_id: str
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class Citation(BaseModel):
    evidence_id: str


class AnswerUsage(BaseModel):
    tokens: int = 0
    cost: float = 0.0
    elapsed_ms: int = 0


class AgentAnswer(BaseModel):
    run_id: str
    status: str = "succeeded"
    mode: str
    answer: str
    claims: list[Claim] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    suggested_actions: list[str] = Field(default_factory=list)
    memory_changes_refs: list[str] = Field(default_factory=list)
    usage: AnswerUsage = Field(default_factory=AnswerUsage)


class AnswerGeneration(BaseModel):
    answer: AgentAnswer
    llm_usage: LLMUsage = Field(default_factory=LLMUsage)


class LLMAnswerGenerator:
    """Generate an AgentAnswer from persisted evidence and current context."""

    def __init__(self, llm: JsonLLM | None = None) -> None:
        self.llm = llm or OpenAIJsonLLM()

    async def generate(
        self,
        *,
        run_id: str,
        goal: str,
        mode: str,
        context: dict[str, Any],
    ) -> AnswerGeneration:
        result: LLMResult = await self.llm.complete_json(
            system=ANSWER_SYSTEM,
            user=ANSWER_USER_TEMPLATE.format(
                goal=goal,
                mode=mode,
                plan=context.get("plan") or {},
                memory=context.get("memory") or {},
                evidence=context.get("evidence") or [],
                tool_results=context.get("tool_results") or [],
            ),
            temperature=0.2,
        )
        data = result.data
        answer = AgentAnswer(
            run_id=run_id,
            status="succeeded",
            mode=mode,
            answer=str(data.get("answer") or "").strip(),
            claims=data.get("claims") or [],
            citations=data.get("citations") or [],
            suggested_actions=data.get("suggested_actions") or [],
            memory_changes_refs=data.get("memory_changes_refs") or [],
        )
        return AnswerGeneration(answer=answer, llm_usage=result.usage)
