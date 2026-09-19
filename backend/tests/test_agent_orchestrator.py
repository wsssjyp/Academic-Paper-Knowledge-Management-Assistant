import pytest

from app.agent.answer import (
    AgentAnswer,
    AnswerGeneration,
    Citation,
    Claim,
)
from app.agent.gateway import ToolGatewayOutcome
from app.agent.llm import LLMUsage
from app.agent.memory import AgentMemoryService
from app.agent.orchestrator import AgentBudget, AgentOrchestrator
from app.agent.planner import PlanDraft, PlannedStep, PlannerOutcome
from app.agent.router import (
    AgentMode,
    RouterDecision,
    RouterOutcome,
)
from app.agent.validator import (
    ValidationOutcome,
    ValidationResult,
)
from app.models.agent import (
    ApprovalStatus,
    ControlCode,
    FailureCode,
    PlanStatus,
    RunStatus,
    StepStatus,
    ToolCallStatus,
    utc_now,
)


class FakeRouter:
    def __init__(
        self,
        decision: RouterDecision | None = None,
        usage: LLMUsage | None = None,
    ):
        self.decision = decision or RouterDecision(
            mode=AgentMode.FIXED,
            allowed_tools=["qdrant_hybrid_search"],
            max_steps=1,
        )
        self.usage = usage or LLMUsage()

    async def route(self, goal, memory):
        return RouterOutcome(decision=self.decision, usage=self.usage)

    def fallback(self):
        return RouterOutcome(decision=self.decision)


class SequentialPlanner:
    def __init__(self, drafts: list[PlanDraft]):
        self.drafts = drafts
        self.calls = 0
        self.feedback = []

    async def create_plan(self, goal, decision, memory, **kwargs):
        self.feedback.append(kwargs.get("feedback"))
        draft = self.drafts[min(self.calls, len(self.drafts) - 1)]
        self.calls += 1
        return PlannerOutcome(draft=draft)


class FakeGateway:
    def __init__(self, store, fail_first: bool = False):
        self.store = store
        self.fail_first = fail_first
        self.calls = 0

    async def execute(
        self,
        run_id,
        step_id,
        tool_name,
        args,
        **kwargs,
    ):
        self.calls += 1
        call = self.store.tool_calls.create(
            run_id,
            step_id,
            f"action-{self.calls}",
            tool_name,
            args_json=args,
        )
        if self.fail_first and self.calls == 1:
            call = self.store.tool_calls.update(
                call.id,
                status=ToolCallStatus.FAILED,
                error_json={"code": "TEST_FAILURE"},
                finished_at=utc_now(),
            )
            return ToolGatewayOutcome(
                status=call.status,
                tool_call=call,
            )
        evidence = self.store.evidence.append(
            run_id,
            "vector",
            f"Evidence from {tool_name}",
            paper_id="paper-1",
            chunk_id=f"chunk-{self.calls}",
        )
        call = self.store.tool_calls.update(
            call.id,
            status=ToolCallStatus.SUCCEEDED,
            result_json={"data": {"evidence": evidence.id}},
            evidence_refs_json=[evidence.id],
            finished_at=utc_now(),
        )
        return ToolGatewayOutcome(
            status=call.status,
            tool_call=call,
            data={"evidence": evidence.id},
        )


class ApprovalGateway(FakeGateway):
    async def execute(
        self,
        run_id,
        step_id,
        tool_name,
        args,
        **kwargs,
    ):
        self.calls += 1
        call = self.store.tool_calls.create(
            run_id,
            step_id,
            f"action-{self.calls}",
            tool_name,
            args_json=args,
            status=ToolCallStatus.PENDING,
        )
        approval = self.store.approvals.create(run_id, call.id)
        call = self.store.tool_calls.update(
            call.id,
            status=ToolCallStatus.AWAITING_APPROVAL,
            approval_id=approval.id,
        )
        self.store.runs.transition(
            run_id,
            RunStatus.WAITING_APPROVAL,
            control_code=ControlCode.APPROVAL_REQUIRED,
            event_type="run.waiting_approval",
        )
        return ToolGatewayOutcome(
            status=call.status,
            tool_call=call,
            approval=approval,
        )

    def approve(self, approval_id: str):
        approval = self.store.approvals.decide(
            approval_id,
            ApprovalStatus.APPROVED,
        )
        call = self.store.tool_calls.get(approval.tool_call_id)
        evidence = self.store.evidence.append(
            call.run_id,
            "vector",
            "Evidence after approval",
            paper_id="paper-1",
            chunk_id="approved-chunk",
        )
        call = self.store.tool_calls.update(
            call.id,
            status=ToolCallStatus.SUCCEEDED,
            result_json={"data": {"evidence": evidence.id}},
            evidence_refs_json=[evidence.id],
            finished_at=utc_now(),
        )
        self.store.runs.transition(
            call.run_id,
            RunStatus.RUNNING,
            event_type="run.resumed",
        )
        return call


class ReferenceGateway(FakeGateway):
    def __init__(self, store):
        super().__init__(store)
        self.resolved_args = []

    async def execute(
        self,
        run_id,
        step_id,
        tool_name,
        args,
        **kwargs,
    ):
        self.calls += 1
        self.resolved_args.append(args)
        step = self.store.steps.get(step_id)
        call = self.store.tool_calls.create(
            run_id,
            step_id,
            step.action_id,
            tool_name,
            args_json=args,
        )
        if tool_name == "qdrant_hybrid_search":
            result_data = {
                "results": [{"paper_id": "1706.03762"}],
            }
        else:
            evidence = self.store.evidence.append(
                run_id,
                "paper",
                "Resolved paper evidence",
                paper_id=str(args["paper_id"]),
            )
            result_data = {"evidence": evidence.id}
        call = self.store.tool_calls.update(
            call.id,
            status=ToolCallStatus.SUCCEEDED,
            result_json={"data": result_data},
            evidence_refs_json=[
                result_data.get("evidence")
            ] if result_data.get("evidence") else [],
            finished_at=utc_now(),
        )
        return ToolGatewayOutcome(
            status=call.status,
            tool_call=call,
            data=result_data,
        )


class EvidenceAnswerGenerator:
    def __init__(self, store):
        self.store = store

    async def generate(self, *, run_id, goal, mode, context):
        evidence = self.store.evidence.list_by_run(run_id)
        evidence_ids = [item.id for item in evidence]
        answer = AgentAnswer(
            run_id=run_id,
            mode=mode,
            answer="Evidence-backed answer.",
            claims=[
                Claim(
                    claim_id="claim-1",
                    claim="The retrieved evidence supports this answer.",
                    evidence_ids=evidence_ids,
                    confidence=0.8,
                )
            ],
            citations=[
                Citation(evidence_id=evidence_id)
                for evidence_id in evidence_ids
            ],
        )
        return AnswerGeneration(answer=answer, llm_usage=LLMUsage(total_tokens=9))


class PassingValidator:
    async def validate(self, answer, run_id, *, goal=""):
        return ValidationOutcome(
            result=ValidationResult(passed=True, confidence=0.9)
        )


def make_draft(step_id: str) -> PlanDraft:
    return PlanDraft(
        mode="fixed",
        summary=f"Plan {step_id}",
        steps=[
            PlannedStep(
                step_id=step_id,
                tool_name="qdrant_hybrid_search",
                args={"query": "retrieval", "k": 3},
            )
        ],
        expected_outcome="evidence",
        estimated_steps=1,
    )


def build_orchestrator(
    store,
    planner,
    gateway,
    *,
    router=None,
    budget=None,
):
    return AgentOrchestrator(
        store,
        router=router or FakeRouter(),
        planner=planner,
        gateway=gateway,
        memory=AgentMemoryService(store),
        validator=PassingValidator(),
        answer_generator=EvidenceAnswerGenerator(store),
        budget=budget
        or AgentBudget(
            max_steps=5,
            max_iterations=8,
            max_tool_calls=8,
            max_replans=1,
            max_time_ms=60_000,
            max_tokens=10_000,
            max_cost=1.0,
        ),
    )


@pytest.mark.asyncio
async def test_orchestrator_completes_evidence_backed_run(
    agent_store,
    agent_run_context,
):
    _, _, _, run = agent_run_context()
    planner = SequentialPlanner([make_draft("step-1")])
    gateway = FakeGateway(agent_store)
    orchestrator = build_orchestrator(agent_store, planner, gateway)

    answer = await orchestrator.run(run.id)

    assert answer is not None
    assert answer.status == "succeeded"
    assert answer.claims[0].evidence_ids
    assert agent_store.runs.get(run.id).status == RunStatus.SUCCEEDED
    assert agent_store.plans.list_by_turn(run.root_turn_id)[0].status == (
        PlanStatus.SUCCEEDED
    )
    assert agent_store.memory.get_latest("run", run.id) is not None


@pytest.mark.asyncio
async def test_orchestrator_replans_after_failed_step(
    agent_store,
    agent_run_context,
):
    _, _, _, run = agent_run_context()
    planner = SequentialPlanner(
        [make_draft("step-1"), make_draft("step-2")]
    )
    gateway = FakeGateway(agent_store, fail_first=True)
    orchestrator = build_orchestrator(agent_store, planner, gateway)

    answer = await orchestrator.run(run.id)

    assert answer is not None
    assert planner.calls == 2
    plans = agent_store.plans.list_by_turn(run.root_turn_id)
    assert [plan.version for plan in plans] == [1, 2]
    assert plans[0].status == PlanStatus.SUPERSEDED
    assert any(
        event.event_type == "plan.replanned"
        for event in agent_store.events.list_after(run.id)
    )


@pytest.mark.asyncio
async def test_orchestrator_fails_closed_on_budget(
    agent_store,
    agent_run_context,
):
    _, _, _, run = agent_run_context()
    planner = SequentialPlanner([make_draft("step-1")])
    gateway = FakeGateway(agent_store)
    orchestrator = build_orchestrator(
        agent_store,
        planner,
        gateway,
        router=FakeRouter(usage=LLMUsage(total_tokens=100)),
        budget=AgentBudget(
            max_steps=5,
            max_iterations=8,
            max_tool_calls=8,
            max_replans=1,
            max_time_ms=60_000,
            max_tokens=1,
            max_cost=1.0,
        ),
    )

    answer = await orchestrator.run(run.id)

    assert answer is None
    current = agent_store.runs.get(run.id)
    assert current.status == RunStatus.FAILED
    assert current.failure_code == FailureCode.BUDGET_EXCEEDED
    assert gateway.calls == 0


@pytest.mark.asyncio
async def test_orchestrator_resumes_after_approval(
    agent_store,
    agent_run_context,
):
    _, _, _, run = agent_run_context()
    planner = SequentialPlanner([make_draft("step-1")])
    gateway = ApprovalGateway(agent_store)
    orchestrator = build_orchestrator(agent_store, planner, gateway)

    paused = await orchestrator.run(run.id)
    assert paused is None
    assert agent_store.runs.get(run.id).status == RunStatus.WAITING_APPROVAL

    approval = agent_store.approvals.list_by_run(run.id)[0]
    gateway.approve(approval.id)
    resumed = await orchestrator.run(run.id)

    assert resumed is not None
    assert agent_store.runs.get(run.id).status == RunStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_orchestrator_resolves_paper_read_from_retrieval_result(
    agent_store,
    agent_run_context,
):
    _, _, _, run = agent_run_context()
    draft = PlanDraft(
        mode="plan_execute",
        summary="Retrieve then read",
        steps=[
            PlannedStep(
                step_id="step-1",
                tool_name="qdrant_hybrid_search",
                args={"query": "retrieval", "k": 1},
            ),
            PlannedStep(
                step_id="step-2",
                tool_name="paper_read",
                args={
                    "paper_id": "$steps.step-1.results[0].paper_id"
                },
                dependencies=["step-1"],
            ),
        ],
        expected_outcome="paper evidence",
        estimated_steps=2,
    )
    router = FakeRouter(
        RouterDecision(
            mode=AgentMode.PLAN_EXECUTE,
            allowed_tools=["qdrant_hybrid_search", "paper_read"],
            max_steps=2,
        )
    )
    gateway = ReferenceGateway(agent_store)
    orchestrator = build_orchestrator(
        agent_store,
        SequentialPlanner([draft]),
        gateway,
        router=router,
    )

    answer = await orchestrator.run(run.id)

    assert answer is not None
    assert gateway.resolved_args[1]["paper_id"] == "1706.03762"
