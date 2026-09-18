"""Deterministic and LLM-based validation for final Agent answers."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.agent.answer import AgentAnswer
from app.agent.llm import JsonLLM, LLMUsage, OpenAIJsonLLM
from app.models.agent import EvidenceRecord
from app.prompts.agent import JUDGE_SYSTEM, JUDGE_USER_TEMPLATE
from app.repositories.agent import AgentStore, agent_store


class ValidationIssue(BaseModel):
    type: str
    claim: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    detail: str = ""


class ValidationResult(BaseModel):
    passed: bool = True
    issues: list[ValidationIssue] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class JudgeResult(BaseModel):
    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class JudgeOutcome(BaseModel):
    result: JudgeResult
    usage: LLMUsage = Field(default_factory=LLMUsage)


class DeterministicValidator:
    def __init__(self, store: AgentStore | None = None) -> None:
        self.store = store or agent_store

    def validate(
        self,
        answer: AgentAnswer,
        run_id: str,
    ) -> ValidationResult:
        issues: list[ValidationIssue] = []
        if not answer.answer.strip():
            issues.append(
                ValidationIssue(
                    type="REQUIRED_FIELD",
                    detail="answer is empty",
                )
            )

        known_ids = {
            evidence.id
            for evidence in self.store.evidence.list_by_run(run_id)
        }
        for claim in answer.claims:
            missing = [
                evidence_id
                for evidence_id in claim.evidence_ids
                if evidence_id not in known_ids
            ]
            if not claim.evidence_ids:
                issues.append(
                    ValidationIssue(
                        type="UNSUPPORTED_CLAIM",
                        claim=claim.claim,
                        detail="claim has no evidence reference",
                    )
                )
            elif missing:
                issues.append(
                    ValidationIssue(
                        type="EVIDENCE_NOT_FOUND",
                        claim=claim.claim,
                        evidence_ids=missing,
                        detail="claim references unknown evidence",
                    )
                )
        for citation in answer.citations:
            if citation.evidence_id not in known_ids:
                issues.append(
                    ValidationIssue(
                        type="EVIDENCE_NOT_FOUND",
                        evidence_ids=[citation.evidence_id],
                        detail="citation references unknown evidence",
                    )
                )
        return ValidationResult(
            passed=not issues,
            issues=issues,
            confidence=0.95 if not issues else 0.0,
        )


class LLMJudge:
    def __init__(self, llm: JsonLLM | None = None) -> None:
        self.llm = llm or OpenAIJsonLLM()

    async def judge(
        self,
        *,
        goal: str,
        answer: AgentAnswer,
        evidence: list[EvidenceRecord],
    ) -> JudgeOutcome:
        result = await self.llm.complete_json(
            system=JUDGE_SYSTEM,
            user=JUDGE_USER_TEMPLATE.format(
                goal=goal,
                answer=answer.answer,
                claims=[
                    claim.model_dump(mode="json")
                    for claim in answer.claims
                ],
                evidence=[
                    {
                        "evidence_id": item.id,
                        "source_type": item.source_type,
                        "paper_id": item.paper_id,
                        "excerpt": item.excerpt,
                        "graph_path": item.graph_path,
                    }
                    for item in evidence
                ],
            ),
            temperature=0,
        )
        return JudgeOutcome(
            result=JudgeResult.model_validate(result.data),
            usage=result.usage,
        )


class ValidationOutcome(BaseModel):
    result: ValidationResult
    usage: LLMUsage = Field(default_factory=LLMUsage)


class AgentValidator:
    def __init__(
        self,
        store: AgentStore | None = None,
        *,
        judge: LLMJudge | None = None,
        use_judge: bool = True,
    ) -> None:
        self.store = store or agent_store
        self.deterministic = DeterministicValidator(self.store)
        self.judge = judge
        self.use_judge = use_judge

    async def validate(
        self,
        answer: AgentAnswer,
        run_id: str,
        *,
        goal: str = "",
    ) -> ValidationOutcome:
        deterministic = self.deterministic.validate(answer, run_id)
        if not deterministic.passed or not self.use_judge:
            return ValidationOutcome(result=deterministic)
        try:
            judge = self.judge or LLMJudge()
            evidence = self.store.evidence.list_by_run(run_id)
            judged = await judge.judge(
                goal=goal,
                answer=answer,
                evidence=evidence,
            )
        except Exception as exc:
            return ValidationOutcome(
                result=ValidationResult(
                    passed=False,
                    issues=[
                        ValidationIssue(
                            type="JUDGE_FAILED",
                            detail=str(exc),
                        )
                    ],
                )
            )
        issues = [*deterministic.issues, *judged.result.issues]
        return ValidationOutcome(
            result=ValidationResult(
                passed=judged.result.passed and not issues,
                issues=issues,
                conflicts=judged.result.conflicts,
                confidence=min(
                    deterministic.confidence,
                    judged.result.confidence,
                ),
            ),
            usage=judged.usage,
        )

    @staticmethod
    def evidence_payload(
        evidence: list[EvidenceRecord],
    ) -> list[dict[str, Any]]:
        return [item.model_dump(mode="json") for item in evidence]
