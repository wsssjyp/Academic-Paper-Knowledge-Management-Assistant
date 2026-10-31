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
SUBTASK_GROUP_BUDGET_SECONDS = 600
COLLABORATION_POLICY = "specialists-v1"
COLLABORATION_MAX_CORRECTIONS = 2

# A durable write claim survives crashes and must block automatic Run recovery.
UNCERTAIN_TOOL_OPERATION_STATUSES = frozenset({"started", "executing", "unknown", "running", "uncertain"})


def require_safe_retry(unknown_operations: bool) -> None:
    if unknown_operations:
        raise ValueError("Resolve unknown operations before retrying")


def collaboration_time_budget(base_ms: int) -> int:
    """Allow the bounded child group to drain before spending parent review time."""
    return base_ms + SUBTASK_GROUP_BUDGET_SECONDS * 1000


SUBTASK_TERMINAL = frozenset({"completed", "failed", "cancelled", "timed_out", "unknown"})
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
RUN_TRANSITIONS = (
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
