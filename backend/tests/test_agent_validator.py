import pytest

from app.agent.answer import AgentAnswer, Citation, Claim
from app.agent.llm import LLMUsage
from app.agent.validator import (
    AgentValidator,
    DeterministicValidator,
    JudgeOutcome,
    JudgeResult,
    ValidationIssue,
)


def _answer(evidence_id: str) -> AgentAnswer:
    return AgentAnswer(
        run_id="run-1",
        mode="fixed",
        answer="Grounded result.",
        claims=[
            Claim(
                claim_id="claim-1",
                claim="The paper reports a result.",
                evidence_ids=[evidence_id],
                confidence=0.8,
            )
        ],
        citations=[Citation(evidence_id=evidence_id)],
    )


def test_deterministic_validator_checks_evidence_existence(agent_store, agent_run_context):
    _, _, _, run = agent_run_context()
    evidence = agent_store.evidence.append(
        run.id,
        "paper",
        "The paper reports a result.",
        paper_id="paper-1",
    )

    valid = DeterministicValidator(agent_store).validate(
        _answer(evidence.id),
        run.id,
    )
    invalid = DeterministicValidator(agent_store).validate(
        _answer("missing-evidence"),
        run.id,
    )

    assert valid.passed is True
    assert invalid.passed is False
    assert invalid.issues[0].type == "EVIDENCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_agent_validator_combines_judge_outcome(agent_store, agent_run_context):
    _, _, _, run = agent_run_context()
    evidence = agent_store.evidence.append(
        run.id,
        "paper",
        "Grounded.",
        paper_id="paper-1",
    )

    class FakeJudge:
        async def judge(self, **kwargs):
            return JudgeOutcome(
                result=JudgeResult(
                    passed=False,
                    issues=[
                        ValidationIssue(
                            type="UNSUPPORTED_CLAIM",
                            claim="The paper reports a result.",
                        )
                    ],
                    confidence=0.7,
                ),
                usage=LLMUsage(total_tokens=13),
            )

    validator = AgentValidator(agent_store, judge=FakeJudge())
    outcome = await validator.validate(
        _answer(evidence.id),
        run.id,
        goal="Check the paper",
    )

    assert outcome.result.passed is False
    assert outcome.usage.total_tokens == 13
