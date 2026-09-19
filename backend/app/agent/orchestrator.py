"""Bounded Agent main state machine."""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.agent.answer import (
    AgentAnswer,
    AnswerGeneration,
    AnswerUsage,
    LLMAnswerGenerator,
)
from app.agent.context import AgentContextBuilder
from app.agent.gateway import ToolGateway, ToolGatewayOutcome, ToolPolicy
from app.agent.llm import LLMUsage, OpenAIJsonLLM
from app.agent.memory import (
    AgentMemoryService,
    MemoryChange,
    MemoryOperation,
    MemorySnapshot,
)
from app.agent.planner import AgentPlanner, PlanDraft, PlannerOutcome
from app.agent.references import (
    StepReferenceError,
    resolve_arguments,
)
from app.agent.router import (
    AgentMode,
    AgentRouter,
    RouterDecision,
    RouterOutcome,
)
from app.agent.tools.registry import ToolRegistry, tool_registry
from app.agent.validator import (
    AgentValidator,
    LLMJudge,
    ValidationOutcome,
)
from app.config import settings
from app.models.agent import (
    FailureCode,
    PlanRecord,
    PlanStatus,
    RunRecord,
    RunStatus,
    StepRecord,
    StepStatus,
    ToolCallRecord,
    ToolCallStatus,
    utc_now,
)
from app.repositories.agent import AgentStore, agent_store


class AgentBudget(BaseModel):
    max_steps: int = Field(default=8, ge=0)
    max_iterations: int = Field(default=12, ge=0)
    max_tool_calls: int = Field(default=20, ge=0)
    max_replans: int = Field(default=1, ge=0)
    max_time_ms: int = Field(default=120_000, ge=0)
    max_tokens: int = Field(default=20_000, ge=0)
    max_cost: float = Field(default=1.0, ge=0.0)

    @classmethod
    def from_settings(cls) -> "AgentBudget":
        return cls(
            max_steps=settings.agent_max_steps,
            max_iterations=settings.agent_max_iterations,
            max_tool_calls=settings.agent_max_tool_calls,
            max_replans=settings.agent_max_replans,
            max_time_ms=settings.agent_max_time_ms,
            max_tokens=settings.agent_max_tokens,
            max_cost=settings.agent_max_cost,
        )


class BudgetUsage(BaseModel):
    steps: int = 0
    iterations: int = 0
    tool_calls: int = 0
    replans: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tokens: int = 0
    cost: float = 0.0

    def add_llm(self, usage: LLMUsage) -> None:
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.tokens += usage.tokens
        self.cost += usage.cost


class AnswerGenerator(Protocol):
    async def generate(
        self,
        *,
        run_id: str,
        goal: str,
        mode: str,
        context: dict[str, Any],
    ) -> AnswerGeneration:
        ...


class AgentOrchestrator:
    """Run Router, Planner, Tool Gateway, Validator, and Memory in order."""

    def __init__(
        self,
        store: AgentStore | None = None,
        *,
        registry: ToolRegistry | None = None,
        policy: ToolPolicy | None = None,
        gateway: ToolGateway | None = None,
        router: Any | None = None,
        planner: Any | None = None,
        validator: Any | None = None,
        memory: AgentMemoryService | None = None,
        answer_generator: AnswerGenerator | None = None,
        context_builder: AgentContextBuilder | None = None,
        budget: AgentBudget | None = None,
    ) -> None:
        self.store = store or agent_store
        self.registry = registry or tool_registry
        self.policy = policy or ToolPolicy()
        self.gateway = gateway or ToolGateway(
            self.store,
            self.registry,
            self.policy,
        )
        llm = OpenAIJsonLLM()
        self.router = router or AgentRouter(llm, self.registry)
        self.planner = planner or AgentPlanner(llm, self.registry)
        self.memory = memory or AgentMemoryService(self.store)
        self.validator = validator or AgentValidator(
            self.store,
            judge=LLMJudge(llm),
        )
        self.answer_generator = answer_generator or LLMAnswerGenerator(llm)
        self.context_builder = context_builder or AgentContextBuilder()
        self.budget = budget or AgentBudget.from_settings()

    async def run(
        self,
        run: RunRecord | str,
    ) -> AgentAnswer | None:
        run_record = self._get_run(run)
        if run_record is None or run_record.status in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            return None

        goal = self._goal(run_record)
        checkpoint = self.store.checkpoints.get_latest(run_record.id)
        usage = self._restore_usage(checkpoint)
        memory = self.memory.load(
            self._conversation_id(run_record),
            run_record.id,
        )

        route = self._restore_route(checkpoint)
        if route is None:
            try:
                routed = await self.router.route(goal, memory.data)
            except Exception:
                routed = self.router.fallback()
            usage.add_llm(routed.usage)
            route = routed.decision
            self.store.runs.update_mode(run_record.id, route.mode.value)
            if self._budget_failure(run_record, usage) is not None:
                return self._fail_budget(run_record, checkpoint, usage)
            self._save_checkpoint(
                run_record,
                None,
                None,
                route,
                memory,
                usage,
            )

        if route.mode == AgentMode.NEEDS_CLARIFICATION:
            self._wait_for_input(run_record, checkpoint, usage)
            return None

        allowed_tools = self._allowed_tools(route)
        plan = self._restore_plan(run_record)
        if plan is None:
            planned = await self._create_plan(
                run_record,
                goal,
                route,
                memory,
                usage,
                checkpoint,
            )
            if planned is None:
                return None
            plan = planned

        while True:
            budget_failure = self._budget_failure(run_record, usage)
            if budget_failure is not None:
                return self._fail_budget(run_record, checkpoint, usage)

            step = self._next_step(plan)
            if step is None:
                break
            if usage.steps >= self.budget.max_steps:
                return self._fail_budget(run_record, checkpoint, usage)

            if usage.iterations >= self.budget.max_iterations:
                return self._fail_budget(run_record, checkpoint, usage)
            usage.iterations += 1

            outcome = self._resume_step_outcome(step)
            if outcome is None:
                if usage.tool_calls >= self.budget.max_tool_calls:
                    return self._fail_budget(run_record, checkpoint, usage)
                step = self.store.steps.update_status(
                    step.id,
                    StepStatus.RUNNING,
                )
                if step is None:
                    raise RuntimeError("failed to mark step running")
                self.store.events.append(
                    run_record.id,
                    "step.started",
                    {
                        "step_id": step.id,
                        "action_id": step.action_id,
                        "tool_name": step.tool_name,
                    },
                )
                self._save_checkpoint(
                    run_record,
                    plan,
                    step,
                    route,
                    memory,
                    usage,
                )
                outcome = await self._execute_step(
                    run_record,
                    step,
                    route,
                    allowed_tools,
                )
                usage.tool_calls += 1

            if outcome.status == ToolCallStatus.AWAITING_APPROVAL:
                self.store.steps.update_status(
                    step.id,
                    StepStatus.WAITING_APPROVAL,
                )
                self._save_checkpoint(
                    run_record,
                    plan,
                    self.store.steps.get(step.id),
                    route,
                    memory,
                    usage,
                )
                return None
            if outcome.status in {
                ToolCallStatus.PENDING,
                ToolCallStatus.EXECUTING,
            }:
                self._save_checkpoint(
                    run_record,
                    plan,
                    step,
                    route,
                    memory,
                    usage,
                )
                return None
            if outcome.status == ToolCallStatus.SUCCEEDED:
                step = self.store.steps.update_status(
                    step.id,
                    StepStatus.SUCCEEDED,
                    evidence_refs_json=outcome.tool_call.evidence_refs_json,
                )
                if step is None:
                    raise RuntimeError("failed to mark step succeeded")
                usage.steps += 1
                self.store.events.append(
                    run_record.id,
                    "step.succeeded",
                    {
                        "step_id": step.id,
                        "evidence_refs": step.evidence_refs_json,
                    },
                )
                self._save_checkpoint(
                    run_record,
                    plan,
                    step,
                    route,
                    memory,
                    usage,
                )
                continue

            self.store.steps.update_status(step.id, StepStatus.FAILED)
            replanned = await self._replan_after_failure(
                run_record,
                goal,
                route,
                memory,
                plan,
                step,
                outcome,
                usage,
                checkpoint,
            )
            if replanned is None:
                return None
            plan = replanned

        answer_generation = await self._generate_answer(
            run_record,
            goal,
            route,
            plan,
            memory,
            usage,
        )
        if answer_generation is None:
            return None
        usage.add_llm(answer_generation.llm_usage)
        if self._budget_failure(run_record, usage) is not None:
            return self._fail_budget(run_record, checkpoint, usage)

        validation = await self.validator.validate(
            answer_generation.answer,
            run_record.id,
            goal=goal,
        )
        usage.add_llm(validation.usage)
        if not validation.result.passed:
            replanned = await self._replan_after_validation(
                run_record,
                goal,
                route,
                memory,
                plan,
                validation,
                usage,
                checkpoint,
            )
            if replanned is None:
                return None
            plan = replanned
            return await self._run_with_plan(
                run_record,
                goal,
                route,
                memory,
                plan,
                allowed_tools,
                usage,
                checkpoint,
            )

        answer = self._finalize_answer(
            run_record,
            answer_generation.answer,
            usage,
        )
        self._commit_memory(run_record, answer)
        self.store.plans.finish(plan.id, PlanStatus.SUCCEEDED)
        self.store.runs.transition(
            run_record.id,
            RunStatus.SUCCEEDED,
            event_type="run.succeeded",
            event_payload={"answer": answer.model_dump(mode="json")},
        )
        self._save_checkpoint(
            run_record,
            plan,
            None,
            route,
            memory,
            usage,
            extra={"answer": answer.model_dump(mode="json")},
        )
        return answer

    async def _run_with_plan(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        memory: MemorySnapshot,
        plan: PlanRecord,
        allowed_tools: list[str],
        usage: BudgetUsage,
        checkpoint,
    ) -> AgentAnswer | None:
        """Continue a re-planned run without recursively re-routing."""
        while True:
            if self._budget_failure(run, usage) is not None:
                return self._fail_budget(run, checkpoint, usage)
            step = self._next_step(plan)
            if step is None:
                break
            if usage.steps >= self.budget.max_steps:
                return self._fail_budget(run, checkpoint, usage)
            if usage.iterations >= self.budget.max_iterations:
                return self._fail_budget(run, checkpoint, usage)
            usage.iterations += 1
            if usage.tool_calls >= self.budget.max_tool_calls:
                return self._fail_budget(run, checkpoint, usage)
            step = self.store.steps.update_status(step.id, StepStatus.RUNNING)
            if step is None:
                raise RuntimeError("failed to mark re-plan step running")
            self.store.events.append(
                run.id,
                "step.started",
                {"step_id": step.id, "tool_name": step.tool_name},
            )
            outcome = await self._execute_step(
                run,
                step,
                route,
                allowed_tools,
            )
            usage.tool_calls += 1
            if outcome.status == ToolCallStatus.AWAITING_APPROVAL:
                self.store.steps.update_status(
                    step.id,
                    StepStatus.WAITING_APPROVAL,
                )
                return None
            if outcome.status == ToolCallStatus.SUCCEEDED:
                self.store.steps.update_status(
                    step.id,
                    StepStatus.SUCCEEDED,
                    evidence_refs_json=outcome.tool_call.evidence_refs_json,
                )
                usage.steps += 1
                self.store.events.append(
                    run.id,
                    "step.succeeded",
                    {
                        "step_id": step.id,
                        "evidence_refs": outcome.tool_call.evidence_refs_json,
                    },
                )
                self._save_checkpoint(
                    run,
                    plan,
                    self.store.steps.get(step.id),
                    route,
                    memory,
                    usage,
                )
                continue
            self.store.steps.update_status(step.id, StepStatus.FAILED)
            return None

        answer_generation = await self._generate_answer(
            run,
            goal,
            route,
            plan,
            memory,
            usage,
        )
        if answer_generation is None:
            return None
        usage.add_llm(answer_generation.llm_usage)
        validation = await self.validator.validate(
            answer_generation.answer,
            run.id,
            goal=goal,
        )
        usage.add_llm(validation.usage)
        if not validation.result.passed:
            self._fail_validation(run, validation)
            return None
        answer = self._finalize_answer(run, answer_generation.answer, usage)
        self._commit_memory(run, answer)
        self.store.plans.finish(plan.id, PlanStatus.SUCCEEDED)
        self.store.runs.transition(
            run.id,
            RunStatus.SUCCEEDED,
            event_type="run.succeeded",
            event_payload={"answer": answer.model_dump(mode="json")},
        )
        self._save_checkpoint(
            run,
            plan,
            None,
            route,
            memory,
            usage,
            extra={"answer": answer.model_dump(mode="json")},
        )
        return answer

    async def _create_plan(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        memory: MemorySnapshot,
        usage: BudgetUsage,
        checkpoint,
    ) -> PlanRecord | None:
        try:
            effective_route = route.model_copy(
                update={"allowed_tools": self._allowed_tools(route)}
            )
            planned: PlannerOutcome = await self.planner.create_plan(
                goal,
                effective_route,
                memory.data,
            )
        except Exception as exc:
            self._fail_run(
                run,
                FailureCode.INTERNAL_ERROR,
                {"error": str(exc), "stage": "planner"},
            )
            return None
        usage.add_llm(planned.usage)
        if self._budget_failure(run, usage) is not None:
            self._fail_budget(run, checkpoint, usage)
            return None
        plan = self._persist_plan(run, planned.draft, route)
        self.store.events.append(
            run.id,
            "plan.created",
            {
                "plan_id": plan.id,
                "version": plan.version,
                "steps": planned.draft.estimated_steps,
            },
        )
        self._save_checkpoint(
            run,
            plan,
            None,
            route,
            memory,
            usage,
        )
        return plan

    def _persist_plan(
        self,
        run: RunRecord,
        draft: PlanDraft,
        route: RouterDecision,
    ) -> PlanRecord:
        plan = self.store.plans.create(
            run.root_turn_id,
            mode=route.mode.value,
            summary=draft.summary,
            expected_outcome=draft.expected_outcome,
            estimated_steps=draft.estimated_steps,
        )
        self.store.runs.attach_plan(run.id, plan.id, plan.version)
        for planned_step in draft.steps:
            tool = self.registry.get(planned_step.tool_name)
            self.store.steps.create(
                plan.id,
                planned_step.step_id,
                planned_step.tool_name,
                args_json=planned_step.args,
                dependencies_json=planned_step.dependencies,
                max_retries=tool.metadata.max_retries,
                expected_output_schema_json={"type": "object"},
            )
        return plan

    async def _replan_after_failure(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        memory: MemorySnapshot,
        plan: PlanRecord,
        step: StepRecord,
        outcome,
        usage: BudgetUsage,
        checkpoint,
    ) -> PlanRecord | None:
        if usage.replans >= self.budget.max_replans:
            self._wait_for_input(run, checkpoint, usage)
            return None
        feedback = [
            {
                "type": "STEP_FAILED",
                "step_id": step.id,
                "tool_name": step.tool_name,
                "tool_call_id": outcome.tool_call.id,
                "status": outcome.status.value,
                "error": outcome.tool_call.error_json,
            }
        ]
        return await self._create_replan(
            run,
            goal,
            route,
            memory,
            plan,
            feedback,
            usage,
            checkpoint,
        )

    async def _replan_after_validation(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        memory: MemorySnapshot,
        plan: PlanRecord,
        validation: ValidationOutcome,
        usage: BudgetUsage,
        checkpoint,
    ) -> PlanRecord | None:
        if usage.replans >= self.budget.max_replans:
            self._fail_validation(run, validation)
            return None
        feedback = [
            issue.model_dump(mode="json")
            for issue in validation.result.issues
        ]
        return await self._create_replan(
            run,
            goal,
            route,
            memory,
            plan,
            feedback,
            usage,
            checkpoint,
        )

    async def _create_replan(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        memory: MemorySnapshot,
        plan: PlanRecord,
        feedback: list[dict[str, Any]],
        usage: BudgetUsage,
        checkpoint,
    ) -> PlanRecord | None:
        self.store.plans.finish(plan.id, PlanStatus.SUPERSEDED)
        try:
            locked_steps = [
                step.action_id
                for step in self.store.steps.list_by_plan(plan.id)
                if step.status == StepStatus.SUCCEEDED
            ]
            effective_route = route.model_copy(
                update={"allowed_tools": self._allowed_tools(route)}
            )
            planned: PlannerOutcome = await self.planner.create_plan(
                goal,
                effective_route,
                memory.data,
                feedback=feedback,
                locked_steps=locked_steps,
            )
            if locked_steps:
                planned.draft = planned.draft.model_copy(
                    update={
                        "steps": [
                            step
                            for step in planned.draft.steps
                            if step.step_id not in locked_steps
                        ]
                    }
                )
        except Exception:
            self._wait_for_input(run, checkpoint, usage)
            return None
        usage.add_llm(planned.usage)
        usage.replans += 1
        if self._budget_failure(run, usage) is not None:
            self._fail_budget(run, checkpoint, usage)
            return None
        new_plan = self._persist_plan(run, planned.draft, route)
        self.store.events.append(
            run.id,
            "plan.replanned",
            {
                "old_plan_id": plan.id,
                "plan_id": new_plan.id,
                "version": new_plan.version,
                "feedback": feedback,
            },
        )
        self._save_checkpoint(
            run,
            new_plan,
            None,
            route,
            memory,
            usage,
            extra={"validator_feedback": feedback},
        )
        return new_plan

    async def _generate_answer(
        self,
        run: RunRecord,
        goal: str,
        route: RouterDecision,
        plan: PlanRecord,
        memory: MemorySnapshot,
        usage: BudgetUsage,
    ) -> AnswerGeneration | None:
        if self._budget_failure(run, usage) is not None:
            return None
        evidence = self.store.evidence.list_by_run(run.id)
        tool_results = [
            {
                "tool_name": call.tool_name,
                "status": call.status.value,
                "result": call.result_json,
                "error": call.error_json,
            }
            for call in self.store.tool_calls.list_by_run(run.id)
        ]
        context = self.context_builder.build(
            goal=goal,
            mode=route.mode.value,
            memory=memory.data,
            plan=plan,
            step=None,
            allowed_tools=self._allowed_tools(route),
            evidence=evidence,
            tool_results=tool_results,
            remaining_budget=self._remaining_budget(run, usage),
        )
        try:
            return await self.answer_generator.generate(
                run_id=run.id,
                goal=goal,
                mode=route.mode.value,
                context=context,
            )
        except Exception:
            self._fail_validation(
                run,
                ValidationOutcome.model_validate(
                    {
                        "result": {
                            "passed": False,
                            "issues": [
                                {
                                    "type": "ANSWER_GENERATION_FAILED",
                                    "detail": "answer generator failed",
                                }
                            ],
                        }
                    }
                ),
            )
            return None

    def _finalize_answer(
        self,
        run: RunRecord,
        answer: AgentAnswer,
        usage: BudgetUsage,
    ) -> AgentAnswer:
        elapsed_ms = self._elapsed_ms(run)
        return answer.model_copy(
            update={
                "run_id": run.id,
                "status": "succeeded",
                "usage": AnswerUsage(
                    tokens=usage.tokens,
                    cost=usage.cost,
                    elapsed_ms=elapsed_ms,
                ),
            }
        )

    def _commit_memory(
        self,
        run: RunRecord,
        answer: AgentAnswer,
    ) -> None:
        evidence_ids = [
            evidence_id
            for claim in answer.claims
            for evidence_id in claim.evidence_ids
        ]
        changes = [
            MemoryChange(
                memory_key=f"runs.{run.id}.answer",
                operation=MemoryOperation.UPDATE,
                value=answer.answer,
                source_refs=[run.id],
                evidence_ids=evidence_ids,
                confidence=0.8,
            )
        ]
        result = self.memory.commit(
            run_id=run.id,
            conversation_id=self._conversation_id(run),
            changes=changes,
        )
        answer.memory_changes_refs = [
            version.id for version in result.versions
        ]

    def _fail_validation(
        self,
        run: RunRecord,
        validation: ValidationOutcome,
    ) -> None:
        self.store.runs.transition(
            run.id,
            RunStatus.FAILED,
            failure_code=FailureCode.VALIDATION_FAILED,
            event_type="run.failed",
            event_payload=validation.result.model_dump(mode="json"),
        )

    def _fail_run(
        self,
        run: RunRecord,
        failure_code: FailureCode,
        payload: dict[str, Any],
    ) -> None:
        current = self.store.runs.get(run.id)
        if current is None or current.status in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            return
        self.store.runs.transition(
            run.id,
            RunStatus.FAILED,
            failure_code=failure_code,
            event_type="run.failed",
            event_payload=payload,
        )

    def _fail_budget(
        self,
        run: RunRecord,
        checkpoint,
        usage: BudgetUsage,
    ) -> None:
        self.store.runs.transition(
            run.id,
            RunStatus.FAILED,
            failure_code=FailureCode.BUDGET_EXCEEDED,
            event_type="run.failed",
            event_payload={
                "failure_code": FailureCode.BUDGET_EXCEEDED.value,
                "usage": usage.model_dump(mode="json"),
                "budget": self.budget.model_dump(mode="json"),
            },
        )
        self._save_checkpoint(
            run,
            None,
            None,
            None,
            self.memory.load(self._conversation_id(run), run.id),
            usage,
        )
        return None

    def _wait_for_input(
        self,
        run: RunRecord,
        checkpoint,
        usage: BudgetUsage,
    ) -> None:
        current = self.store.runs.get(run.id)
        if current is None or current.status not in {
            RunStatus.RUNNING,
            RunStatus.PAUSED,
        }:
            return
        self.store.runs.transition(
            run.id,
            RunStatus.WAITING_FOR_INPUT,
            control_code="WAITING_FOR_INPUT",
            event_type="run.waiting_for_input",
        )
        self._save_checkpoint(
            run,
            self._restore_plan(run),
            None,
            None,
            self.memory.load(self._conversation_id(run), run.id),
            usage,
        )

    def _save_checkpoint(
        self,
        run: RunRecord,
        plan: PlanRecord | None,
        step: StepRecord | None,
        route: RouterDecision | None,
        memory: MemorySnapshot,
        usage: BudgetUsage,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        current = self.store.runs.get(run.id)
        if current is None:
            return
        payload: dict[str, Any] = {
            "route": (
                route.model_dump(mode="json")
                if route is not None
                else None
            ),
            "plan_id": plan.id if plan is not None else current.plan_id,
            "current_step_id": step.id if step is not None else None,
            "budget": usage.model_dump(mode="json"),
            "memory_snapshot": memory.data,
        }
        if extra:
            payload.update(extra)
        self.store.checkpoints.create(
            run.id,
            current.status,
            current.mode,
            payload,
        )

    def _budget_failure(
        self,
        run: RunRecord,
        usage: BudgetUsage,
    ) -> str | None:
        if usage.tokens > self.budget.max_tokens:
            return "max_tokens"
        if usage.cost > self.budget.max_cost:
            return "max_cost"
        if self._elapsed_ms(run) > self.budget.max_time_ms:
            return "max_time_ms"
        return None

    def _remaining_budget(
        self,
        run: RunRecord,
        usage: BudgetUsage,
    ) -> dict[str, int | float]:
        return {
            "steps": max(0, self.budget.max_steps - usage.steps),
            "iterations": max(
                0,
                self.budget.max_iterations - usage.iterations,
            ),
            "tool_calls": max(
                0,
                self.budget.max_tool_calls - usage.tool_calls,
            ),
            "replans": max(0, self.budget.max_replans - usage.replans),
            "tokens": max(0, self.budget.max_tokens - usage.tokens),
            "cost": max(0.0, self.budget.max_cost - usage.cost),
            "time_ms": max(
                0,
                self.budget.max_time_ms - self._elapsed_ms(run),
            ),
        }

    def _allowed_tools(self, route: RouterDecision) -> list[str]:
        resolved = self.policy.resolve_allowed_tools(
            route.mode.value,
            route.allowed_tools,
        )
        if resolved is None:
            return list(route.allowed_tools)
        return sorted(resolved)

    async def _execute_step(
        self,
        run: RunRecord,
        step: StepRecord,
        route: RouterDecision,
        allowed_tools: list[str],
    ) -> ToolGatewayOutcome:
        try:
            resolved_args = self._resolve_step_args(run.id, step)
        except StepReferenceError as exc:
            return self._reference_failure_outcome(run.id, step, exc)
        return await self.gateway.execute(
            run.id,
            step.id,
            step.tool_name,
            resolved_args,
            mode=route.mode.value,
            router_allowed_tools=allowed_tools,
        )

    def _resolve_step_args(
        self,
        run_id: str,
        step: StepRecord,
    ) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for call in self.store.tool_calls.list_by_run(run_id):
            if call.status != ToolCallStatus.SUCCEEDED or call.result_json is None:
                continue
            data = call.result_json.get("data")
            if data is not None:
                results[call.action_id] = data
        resolved = resolve_arguments(step.args_json, results)
        if not isinstance(resolved, dict):
            raise StepReferenceError("resolved step args must be an object")
        return resolved

    def _reference_failure_outcome(
        self,
        run_id: str,
        step: StepRecord,
        error: StepReferenceError,
    ) -> ToolGatewayOutcome:
        idempotency_key = self.store.tool_calls.build_idempotency_key(
            step.tool_name,
            step.action_id,
            step.args_json,
        )
        existing = self.store.tool_calls.find_by_idempotency_key(
            idempotency_key
        )
        if existing is not None:
            return ToolGatewayOutcome(
                status=existing.status,
                tool_call=existing,
                data=(
                    existing.result_json.get("data")
                    if existing.result_json
                    else None
                ),
            )
        call = self.store.tool_calls.create(
            run_id,
            step.id,
            step.action_id,
            step.tool_name,
            args_json=step.args_json,
            arguments_snapshot_json=step.args_json,
            idempotency_key=idempotency_key,
        )
        call = self.store.tool_calls.update(
            call.id,
            status=ToolCallStatus.FAILED,
            error_json={
                "code": "INPUT_INVALID",
                "message": str(error),
            },
            finished_at=utc_now(),
        )
        return ToolGatewayOutcome(
            status=ToolCallStatus.FAILED,
            tool_call=call,
        )

    def _restore_route(
        self,
        checkpoint,
    ) -> RouterDecision | None:
        if checkpoint is None:
            return None
        payload = checkpoint.payload_json.get("route")
        if not isinstance(payload, dict):
            return None
        return RouterDecision.model_validate(payload)

    def _restore_plan(self, run: RunRecord) -> PlanRecord | None:
        current = self.store.runs.get(run.id) or run
        if current.plan_id is None:
            return None
        return self.store.plans.get(current.plan_id)

    def _resume_step_outcome(
        self,
        step: StepRecord,
    ) -> Any | None:
        calls = self.store.tool_calls.list_by_step(step.id)
        if not calls:
            return None
        call = calls[-1]
        if call.status in {
            ToolCallStatus.SUCCEEDED,
            ToolCallStatus.AWAITING_APPROVAL,
            ToolCallStatus.PENDING,
            ToolCallStatus.EXECUTING,
            ToolCallStatus.FAILED,
            ToolCallStatus.UNKNOWN,
        }:
            from app.agent.gateway import ToolGatewayOutcome

            return ToolGatewayOutcome(
                status=call.status,
                tool_call=call,
                approval=(
                    self.store.approvals.get(call.approval_id)
                    if call.approval_id
                    else None
                ),
                data=(
                    call.result_json.get("data")
                    if call.result_json
                    else None
                ),
            )
        return None

    def _next_step(self, plan: PlanRecord) -> StepRecord | None:
        for step in self.store.steps.list_by_plan(plan.id):
            if step.status in {
                StepStatus.SUCCEEDED,
                StepStatus.SKIPPED,
                StepStatus.CANCELLED,
            }:
                continue
            return step
        return None

    def _restore_usage(self, checkpoint) -> BudgetUsage:
        if checkpoint is None:
            return BudgetUsage()
        payload = checkpoint.payload_json.get("budget")
        if not isinstance(payload, dict):
            return BudgetUsage()
        return BudgetUsage.model_validate(payload)

    def _goal(self, run: RunRecord) -> str:
        turn = self.store.turns.get(run.root_turn_id)
        if turn is None:
            return ""
        return turn.content

    def _conversation_id(self, run: RunRecord) -> str:
        job = self.store.jobs.get(run.job_id)
        if job is None:
            raise RuntimeError(f"job not found: {run.job_id}")
        return job.conversation_id

    @staticmethod
    def _elapsed_ms(run: RunRecord) -> int:
        started = run.started_at or run.created_at
        return max(0, int((utc_now() - started).total_seconds() * 1000))

    def _get_run(self, value: RunRecord | str) -> RunRecord | None:
        if isinstance(value, RunRecord):
            return self.store.runs.get(value.id)
        return self.store.runs.get(value)


agent_orchestrator = AgentOrchestrator()
