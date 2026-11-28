"""Sole source for graph topology, control rules and Run lifecycle."""

from types import MappingProxyType
from .types import ConditionalEdge, ControlFacts, GraphDefinition, RouteFacts, CheckpointVersionFacts, GRAPH_VERSION

START_NODE = "__start__"
END_NODE = "__end__"
CORE_NODES = ("context", "agent", "model", "context_recovery", "tools", "approval", "validate", "finalize",
              "intent_router", "intent_clarification", "intent_recovery")
MAIN_MIDDLEWARE = (
    "thread_data", "workspace_task", "uploads", "memory", "memory_update",
    "clarification", "todo",
)
ROUTE_PRIORITY = ("approval", "tools", "validate", "agent")

# Child tasks never enter the main Run queue, nor recursively delegate.
SUBTASK_MAX_PARALLEL = 2
SUBTASK_MAX_REVISIONS = 2
SUBTASK_MAX_RECOVERIES = 2  # Replacements and review revisions share this allowance.
SUBTASK_GROUP_BUDGET_SECONDS = 600
COLLABORATION_POLICY = "specialists-v1"
COLLABORATION_MAX_CORRECTIONS = 2
ANSWER_FORMAT_MAX_CORRECTIONS = 2
RESEARCH_HANDOFF_MODEL_RESERVE = 1
RESEARCH_WAIT_SECONDS = 30

# A durable write claim survives crashes and must block automatic Run recovery.
UNCERTAIN_TOOL_OPERATION_STATUSES = frozenset({"started", "executing", "unknown", "running", "uncertain"})


def require_safe_retry(unknown_operations: bool) -> None:
    if unknown_operations:
        raise ValueError("Resolve unknown operations before retrying")


def collaboration_time_budget(base_ms: int) -> int:
    """Allow the bounded child group to drain before spending parent review time."""
    return base_ms + SUBTASK_GROUP_BUDGET_SECONDS * 1000


SUBTASK_TERMINAL = frozenset({"completed", "failed", "cancelled", "timed_out", "unknown"})


def research_wait_enabled(control):
    from app.services.crosspaper_evidence import RECOVERED_RUN_STRATEGIES

    return control.get("crosspaper_strategy") in RECOVERED_RUN_STRATEGIES


def research_uses_selected_papers(control):
    options = control.get("research_options", {})
    roles = (control.get("collaboration_plan") or {}).get("required_roles")
    return (research_wait_enabled(control) and bool(options.get("selected_paper_ids"))
            and not options.get("selected_material_ids") and roles in (None, ["researcher"]))


def continue_research_wait(control, receipt, attempt, remaining_tools):
    output = receipt.get("output", {})
    rows = output.get("subtasks", [])
    return (research_wait_enabled(control) and receipt["status"] == "ok" and bool(rows)
            and not output.get("pending_review_ids")
            and any(row["status"] not in SUBTASK_TERMINAL for row in rows)
            and attempt + 1 < SUBTASK_GROUP_BUDGET_SECONDS // RESEARCH_WAIT_SECONDS
            and remaining_tools > 2)


def research_delivery_ready(control, subtasks):
    plan = control.get("collaboration_plan") or {}
    return (research_wait_enabled(control) and plan.get("required_roles") == ["researcher"]
            and not control.get("task_type") and not control.get("research_options", {}).get("selected_material_ids")
            and any(row.get("review", {}).get("status") == "accepted" and row.get("crosspaper_review")
                    for row in subtasks)
            and all(row["status"] in SUBTASK_TERMINAL and row.get("review", {}).get("status") != "pending"
                    for row in subtasks))


def subtask_recovery_metadata(record: dict, siblings: list[dict]) -> dict:
    """Admission rule, rechecked under the parent SQL lock before insertion.

    Goal text and tool-call IDs never identify recovery budgets. Governed intent
    tasks identify the work; legacy plans conservatively have one work item per role.
    """
    payload = record.get("payload", {})
    if not payload.get("role"):
        return {}
    identifiers = set(payload.get("intent_task_ids", []))
    revision, role = payload.get("intent_revision"), payload["role"]
    related = [row for row in siblings if row.get("payload", {}).get("role") == role
               and row["payload"].get("intent_revision") == revision
               and (not identifiers or not row["payload"].get("intent_task_ids")
                    or identifiers & set(row["payload"].get("intent_task_ids", [])))]
    replacement = payload.get("replaces_subtask_id")
    if not replacement:
        if related:
            raise ValueError("This goal already has an attempt; review it and explicitly use replaces_subtask_id, or consume its accepted result")
        return {"lineage_id": record["id"], "recovery_count": 0}
    previous = next((row for row in siblings if row["id"] == replacement), None)
    if (previous is None or previous not in related or previous.get("user_id") != record.get("user_id")
            or previous.get("project_id") != record.get("project_id")):
        raise ValueError("Replacement must belong to the same owner, project, role, intent revision and goal")
    old = previous["payload"]
    if identifiers != set(old.get("intent_task_ids", [])):
        raise ValueError("Replacement cannot change its governed intent tasks")
    result = previous.get("result") or {}
    if result.get("review", {}).get("status") != "blocked":
        raise ValueError("Review the failed attempt as blocked before requesting a replacement")
    if previous["status"] not in {"failed", "cancelled", "timed_out", "completed"}:
        raise ValueError("Unknown or active operations cannot be replaced")
    if result.get("handoff", {}).get("status") == "needs_input":
        raise ValueError("Missing input requires user clarification, not another attempt")
    if result.get("has_unknown_operations") or (old.get("may_mutate") and previous["status"] != "completed"):
        raise ValueError("Possible unknown mutations require reconciliation before replacement")
    lineage = old.get("lineage_id") or previous["id"]
    if any(row["id"] != previous["id"] and row["payload"].get("lineage_id", row["id"]) == lineage
           and int(row["payload"].get("recovery_count", row["payload"].get("revision_round", 0)))
           >= int(old.get("recovery_count", old.get("revision_round", 0))) for row in related):
        raise ValueError("An attempt in this lineage has already been replaced")
    count = max(int(old.get("recovery_count", 0)), int(old.get("revision_round", 0))) + 1
    if count > SUBTASK_MAX_RECOVERIES:
        raise ValueError("Subtask recovery limit reached (including review revisions)")
    return {"lineage_id": lineage, "recovery_count": count}
SUBTASK_TRANSITIONS = MappingProxyType({
    "queued": frozenset({"running", "cancelled", "timed_out"}),
    "running": frozenset({"queued", "completed", "failed", "cancelled", "timed_out", "unknown"}),
})


def require_subtask_transition(source: str, target: str) -> None:
    if target not in SUBTASK_TRANSITIONS.get(source, ()):
        raise ValueError(f"Illegal subtask transition {source} -> {target}")


def subtask_parent_action(parent_status: str, authorized: bool = True) -> str:
    if not authorized or parent_status in {"completed", "cancelled", "failed", "interrupted"}:
        return "cancel"
    return "execute" if parent_status == "running" else "wait"


def run_execution_branch(run) -> str:
    """Button compilation is deterministic and never enters a model graph."""
    return "workspace_compile" if (getattr(run, "kind", None) == "compile" and
        (run.input_json or {}).get("execution_kind") == "workspace_compile") else "graph"


def require_current_checkpoint(facts: CheckpointVersionFacts) -> None:
    """Only absent or explicitly current checkpoints may enter execution."""
    if facts.exists and facts.graph_version != GRAPH_VERSION:
        raise RunTransitionConflict("Checkpoint graph version is incompatible; local maintenance is required")


def route_after_agent(facts: RouteFacts) -> str:
    """Priority is approval > tools > final validation > next model call."""
    if facts.unresolved_approval:
        return "approval"
    if facts.pending_calls:
        return "tools"
    if facts.final_answer:
        return "validate"
    return "agent"


def route_context(state: dict) -> str:
    """Preparation commits before generation, including old agent checkpoints."""
    if state.get("context_state", {}).get("recoverable_error"):
        return "context_recovery"
    if state.get("control", {}).get("intent_router_mode") == "on":
        intent = state.get("intent_state", {})
        if intent.get("status") == "failed":
            return "intent_recovery"
        if intent.get("status") != "recognized":
            return "intent_router"
        if intent.get("decision", {}).get("needs_clarification"):
            return "intent_clarification"
    return "model"


def require_intent_recovery(resume: dict) -> None:
    if resume.get("type") != "intent_recovery":
        raise ValueError("Intent recovery must resume the same Run")


def require_context_recovery(resume: dict) -> None:
    if resume.get("type") != "context_recovery":
        raise ValueError("Context recovery must resume the same Run")


def agent_control(facts: ControlFacts) -> str:
    """Stop rules precede model invocation, preserving existing behavior."""
    if facts.final_answer:
        return "already_answered"
    if facts.cancellation_requested:
        return "cancelled"
    if facts.needs_clarification:
        return "clarification"
    if facts.workspace_task and not facts.task_authorized:
        return "unauthorized"
    return "execute"


def invocation_control(facts: ControlFacts) -> str:
    if facts.same_run and facts.pending:
        return "require_resume" if facts.interrupted else "continue"
    if facts.same_run and facts.final_answer:
        return "return_saved"
    if facts.pending:
        return "unfinished"
    return "start"


def can_resume(facts: ControlFacts) -> bool:
    return facts.same_run and facts.interrupted


def can_cancel(facts: ControlFacts) -> bool:
    return facts.same_run


def termination_summary(status: str) -> str:
    if status not in {"cancelled", "failed", "interrupted"}:
        raise ValueError("Unsupported graph termination status")
    return "运行已取消。" if status == "cancelled" else "任务执行失败，已停止。"


def final_status(control: dict) -> str:
    return "cancelled" if control.get("cancellation_requested") else "completed"


def _execution_definition(name: str, middleware: tuple[str, ...]) -> GraphDefinition:
    before = tuple(f"before_{item}" for item in middleware)
    after = tuple(f"after_{item}" for item in middleware)
    before_chain = (START_NODE, *before, "context", "agent")
    after_chain = ("validate", *after, "finalize", END_NODE)
    return GraphDefinition(
        name=name, nodes=(*CORE_NODES, *before, *after), middleware=middleware,
        edges=(*zip(before_chain, before_chain[1:]), ("approval", "tools"), ("context_recovery", "agent"),
               ("intent_router", "agent"), ("intent_clarification", "agent"), ("intent_recovery", "agent"),
               *zip(after_chain, after_chain[1:])),
        conditional_edges=(ConditionalEdge("agent", ("context_recovery", "model", "intent_router", "intent_clarification", "intent_recovery")),
                           ConditionalEdge("model", ROUTE_PRIORITY),
                           ConditionalEdge("tools", ROUTE_PRIORITY)),
    )


MAIN_GRAPH = _execution_definition("main", MAIN_MIDDLEWARE)
SUBAGENT_GRAPH = _execution_definition("subagent", ())
GRAPH_DEFINITIONS = MappingProxyType({"main": MAIN_GRAPH, "subagent": SUBAGENT_GRAPH})


def history_definition(nodes: tuple[str, ...]) -> GraphDefinition:
    """History nodes are inert: START -> each saved node -> END."""
    return GraphDefinition("history", nodes,
        tuple(edge for node in nodes for edge in ((START_NODE, node), (node, END_NODE))), ())


# RUN LIFECYCLE DEFINITIONS

from .types import RunStatus, RunEvent, RunTransitionFacts, RunTransitionRule, RunTransitionConflict, RunAdmissionUnavailable

RUN_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})


def _owned(f: RunTransitionFacts) -> bool:
    return f.owner_matches and f.graph_matches


def _active(f: RunTransitionFacts) -> bool:
    return _owned(f) and f.active_matches


def _safe_active(f: RunTransitionFacts) -> bool:
    return _active(f) and not f.unknown_operations


def _claim(f: RunTransitionFacts) -> bool:
    return (_owned(f) and f.active_available and f.queue_first
            and f.queue_unblocked and not f.unknown_operations)


def _wait(f: RunTransitionFacts) -> bool:
    return _active(f) and f.checkpoint_matches and f.interrupt_matches


def _resume(f: RunTransitionFacts) -> bool:
    return _safe_active(f) and f.checkpoint_matches and f.interrupt_matches


def _resume_approval(f: RunTransitionFacts) -> bool:
    return _resume(f) and f.approvals_resolved


def _maintenance_interrupt(f: RunTransitionFacts) -> bool:
    return f.owner_matches and (f.graph_matches or f.maintenance_graph_matches)


def _continue(f: RunTransitionFacts) -> bool:
    return _safe_active(f) and (f.checkpoint_matches or not f.initial_input_committed)


def _requeue(f: RunTransitionFacts) -> bool:
    return _safe_active(f) and not f.initial_input_committed




# Each source is deliberately explicit; terminal states never re-enter execution.
def _budget_continue(f: RunTransitionFacts) -> bool:
    return (_owned(f) and f.active_available and f.queue_unblocked and f.checkpoint_matches
            and not f.unknown_operations and f.budget_adjustment_valid)


RUN_TRANSITIONS = (
    RunTransitionRule("failed", RunEvent.BUDGET_CONTINUE, "queued", _budget_continue),
    RunTransitionRule(None, RunEvent.CREATE, "queued", _owned),
    RunTransitionRule("queued", RunEvent.CLAIM, "running", _claim),
    RunTransitionRule("running", RunEvent.WAIT_APPROVAL, "waiting_for_approval", _wait),
    RunTransitionRule("running", RunEvent.WAIT_INPUT, "waiting_for_input", _wait),
    RunTransitionRule("waiting_for_approval", RunEvent.RESUME_APPROVAL, "running", _resume_approval),
    RunTransitionRule("waiting_for_input", RunEvent.RESUME_INPUT, "running", _resume),
    RunTransitionRule("running", RunEvent.COMPLETE, "completed", _safe_active),
    RunTransitionRule("completed", RunEvent.COMPLETE, "completed", _owned, True),
    RunTransitionRule("queued", RunEvent.FAIL, "failed", _owned),
    RunTransitionRule("running", RunEvent.FAIL, "failed", _active),
    RunTransitionRule("waiting_for_approval", RunEvent.FAIL, "failed", _active),
    RunTransitionRule("waiting_for_input", RunEvent.FAIL, "failed", _active),
    RunTransitionRule("queued", RunEvent.CANCEL, "cancelled", _owned),
    RunTransitionRule("running", RunEvent.CANCEL, "cancelled", _active),
    RunTransitionRule("waiting_for_approval", RunEvent.CANCEL, "cancelled", _active),
    RunTransitionRule("waiting_for_input", RunEvent.CANCEL, "cancelled", _active),
    RunTransitionRule("interrupted", RunEvent.CANCEL, "cancelled", _owned),
    RunTransitionRule("cancelled", RunEvent.CANCEL, "cancelled", _owned, True),
    RunTransitionRule("queued", RunEvent.INTERRUPT, "interrupted", _owned),
    RunTransitionRule("running", RunEvent.INTERRUPT, "interrupted", _active),
    RunTransitionRule("waiting_for_approval", RunEvent.INTERRUPT, "interrupted", _active),
    RunTransitionRule("waiting_for_input", RunEvent.INTERRUPT, "interrupted", _active),
    RunTransitionRule("queued", RunEvent.MAINTENANCE_INTERRUPT, "interrupted", _maintenance_interrupt),
    RunTransitionRule("running", RunEvent.MAINTENANCE_INTERRUPT, "interrupted", _maintenance_interrupt),
    RunTransitionRule("waiting_for_approval", RunEvent.MAINTENANCE_INTERRUPT, "interrupted", _maintenance_interrupt),
    RunTransitionRule("waiting_for_input", RunEvent.MAINTENANCE_INTERRUPT, "interrupted", _maintenance_interrupt),
    RunTransitionRule("running", RunEvent.REQUEUE, "queued", _requeue),
    RunTransitionRule("running", RunEvent.CONTINUE, "running", _continue, True),
)


def resolve_run_transition(source: str | None, event: RunEvent | str,
                           facts: RunTransitionFacts) -> RunTransitionRule:
    for rule in RUN_TRANSITIONS:
        if rule.source == source and rule.event == event:
            if not rule.guard(facts):
                if (event == RunEvent.CLAIM and _owned(facts) and not facts.unknown_operations
                        and (not facts.active_available or not facts.queue_first or not facts.queue_unblocked)):
                    raise RunAdmissionUnavailable("Conversation is busy or an earlier Run is queued")
                raise RunTransitionConflict(f"Run transition guard rejected {source} / {event}")
            return rule
    raise RunTransitionConflict(f"Illegal Run transition {source} / {event}")


def interruption_event(payload: dict) -> RunEvent:
    return RunEvent.WAIT_INPUT if payload.get("type") in {"information_request", "context_recovery", "intent_recovery"} else RunEvent.WAIT_APPROVAL


def interruption_status(payload: dict) -> str:
    return "waiting_for_input" if interruption_event(payload) == RunEvent.WAIT_INPUT else "waiting_for_approval"


def resumption_event(source: str) -> RunEvent:
    if source == "waiting_for_approval":
        return RunEvent.RESUME_APPROVAL
    if source == "waiting_for_input":
        return RunEvent.RESUME_INPUT
    raise RunTransitionConflict("Run is not waiting for input")
