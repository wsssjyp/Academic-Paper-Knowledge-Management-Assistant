"""Namespaced graph state for the agent runtime."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

GRAPH_VERSION = "agent-state-v1"


@dataclass(frozen=True)
class CheckpointVersionFacts:
    exists: bool = False
    graph_version: str | None = None


@dataclass(frozen=True)
class RouteFacts:
    pending_calls: bool = False
    unresolved_approval: bool = False
    final_answer: bool = False


@dataclass(frozen=True)
class ControlFacts:
    final_answer: bool = False
    cancellation_requested: bool = False
    needs_clarification: bool = False
    workspace_task: bool = False
    task_authorized: bool = False
    same_run: bool = False
    pending: bool = False
    interrupted: bool = False


@dataclass(frozen=True)
class ConditionalEdge:
    source: str
    targets: tuple[str, ...]


@dataclass(frozen=True)
class GraphDefinition:
    name: str
    nodes: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    conditional_edges: tuple[ConditionalEdge, ...]
    middleware: tuple[str, ...] = ()


class ThreadData(TypedDict, total=False):
    user_id: str
    thread_id: str
    title: str
    metadata: dict[str, Any]


class MemoryState(TypedDict, total=False):
    recent_messages: list[dict[str, Any]]
    summary: str
    global_profile: dict[str, Any]
    thread_profile: dict[str, Any]
    memory26: dict[str, Any]
    work_notes: dict[str, Any]


class ControlState(TypedDict, total=False):
    intent_router_mode: str
    intent_constraints: dict[str, Any]
    run_id: str
    root_run_id: str
    read_only_scope: bool
    status: str
    mode: str
    max_steps: int
    max_iterations: int
    max_tool_calls: int
    approval_granted: bool
    cancellation_requested: bool
    project_id: str | None
    task_type: str | None
    target_path: str | None
    target_range: dict[str, int] | None
    attachment_ids: list[str]
    task_authorized: bool
    research_options: dict[str, Any]
    structured_research: bool
    max_time_ms: int
    collaboration_policy: str
    collaboration_plan: dict[str, Any]
    collaboration_corrections: int
    specialist_role: str
    crosspaper_collected: bool
    crosspaper_handoff_only: bool
    crosspaper_strategy: str | None
    crosspaper_required_plan: dict
    crosspaper_answer_only: bool
    research_wait_attempt: int
    research_question: str | None
    skill_pins: list[dict[str, Any]]
    input_evidence: list[dict[str, Any]]
    source_subtask_ids: list[str]
    subtask_id: str
    task_group_id: str
    output_dir: str
    subtask_lease_token: str


class TodoItem(TypedDict, total=False):
    id: str
    text: str
    status: str


class AgentState(TypedDict, total=False):
    intent_state: dict[str, Any]
    messages: Annotated[list[AnyMessage], add_messages]
    context_state: dict[str, Any]
    context_input: list[AnyMessage]
    context_memory_update: dict[str, Any]
    thread_data: ThreadData
    todo: list[TodoItem]
    memory: MemoryState
    receipts: list[dict[str, Any]]
    control: ControlState
    final_answer: dict[str, Any] | None
    evidence: list[dict[str, Any]]
    validation: dict[str, Any]
    pending_tool_call: dict[str, Any] | None
    pending_tool_calls: list[dict[str, Any]]
    approval_decision: dict[str, Any] | None
    approval_actions: dict[str, str]
    interrupt_id: str | None
    interrupt_type: str | None
    clarification: str | None
    workspace: dict[str, Any]
    model_iterations: int
    tool_cursor: int
    budget_state: dict[str, Any]
    subagents: list[dict[str, Any]]
    memory_sync: dict[str, Any]
    delivery: dict[str, Any]


from dataclasses import dataclass
from enum import Enum
from typing import Callable


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_for_approval"
    WAITING_INPUT = "waiting_for_input"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class RunEvent(str, Enum):
    CREATE = "create"
    CLAIM = "claim"
    WAIT_APPROVAL = "wait_approval"
    WAIT_INPUT = "wait_input"
    RESUME_APPROVAL = "resume_approval"
    RESUME_INPUT = "resume_input"
    COMPLETE = "complete"
    FAIL = "fail"
    CANCEL = "cancel"
    INTERRUPT = "interrupt"
    MAINTENANCE_INTERRUPT = "maintenance_interrupt"
    REQUEUE = "requeue"
    CONTINUE = "continue"
    BUDGET_CONTINUE = "budget_continue"


@dataclass(frozen=True)
class RunTransitionFacts:
    owner_matches: bool
    graph_matches: bool
    active_matches: bool = False
    active_available: bool = False
    queue_first: bool = False
    queue_unblocked: bool = False
    checkpoint_matches: bool = False
    interrupt_matches: bool = False
    approvals_resolved: bool = False
    unknown_operations: bool = False
    initial_input_committed: bool = True
    maintenance_graph_matches: bool = False
    budget_adjustment_valid: bool = False


class RunTransitionConflict(ValueError):
    """A rejected lifecycle transition; it is not an execution failure."""


class RunAdmissionUnavailable(RunTransitionConflict):
    """A legal queued Run cannot yet claim this conversation."""


@dataclass(frozen=True)
class RunTransitionRule:
    source: str | None
    event: RunEvent
    target: str
    guard: Callable[[RunTransitionFacts], bool]
    idempotent: bool = False
