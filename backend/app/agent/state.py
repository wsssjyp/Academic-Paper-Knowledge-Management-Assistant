"""Namespaced graph state for the agent runtime."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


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


class ControlState(TypedDict, total=False):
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
    max_time_ms: int


class TodoItem(TypedDict, total=False):
    id: str
    text: str
    status: str


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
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
