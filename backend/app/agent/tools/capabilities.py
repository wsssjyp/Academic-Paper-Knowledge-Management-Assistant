"""ToolSpec and registry abstractions shared by tools and skills."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict


class ToolContext(BaseModel):
    """Runtime context supplied to every tool invocation."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    execution_policy: dict[str, Any] | None = None
    run_id: str = ""
    user_id: str = "default_user"
    thread_id: str = ""
    root_run_id: str = ""
    tool_call_id: str = ""
    allowed_tools: list[str] = []
    read_only_scope: bool = False
    attempts_used: int = 0
    record_attempt: Any = None
    project_id: str | None = None
    task_type: str | None = None
    target_path: str | None = None
    task_authorized: bool = False
    shared_write_authorized: bool = False
    research_options: dict[str, Any] = {}
    research_graph_generation: str | None = None
    submit_graph_shadow: Any = None
    skill_versions: list[dict[str, Any]] = []
    instruction_version: Any = None
    task_group_id: str = ""
    subtask_id: str | None = None
    subtask_lease_token: str | None = None
    output_dir: str | None = None
    specialist_role: str | None = None
    skill_pins: list[dict[str, Any]] = []
    input_evidence: list[dict[str, Any]] = []
    collaboration_policy: str | None = None
    delegable_tools: list[str] = []
    source_subtask_ids: list[str] = []
    intent_decision: dict[str, Any] | None = None
    intent_revision: int | None = None
    intent_constraints: dict[str, Any] = {}
    crosspaper_collect: Any = None
    crosspaper_strategy: str | None = None
    research_question: str | None = None


ToolHandler = Callable[[BaseModel, ToolContext], Awaitable[dict[str, Any]]]


@dataclass(slots=True)
class ToolSpec:
    """Declarative governance metadata for one callable capability."""

    name: str
    description: str
    args_schema: type[BaseModel]
    handler: ToolHandler
    read_only: bool = True
    requires_approval: bool = False
    idempotent: bool = False
    # Idempotence permits safe repetition; mutable observations are never snapshots.
    cache_results: bool | None = None
    timeout_seconds: float = 30.0
    tags: tuple[str, ...] = field(default_factory=tuple)
    visibility: str = "always"
    modes: tuple[str, ...] = field(default_factory=tuple)
    intents: tuple[str, ...] = field(default_factory=tuple)
    roles: tuple[str, ...] = field(default_factory=tuple)
    remote: bool = False
    # Arbitrary commands must never be replayed after an ambiguous timeout.
    retryable: bool = True

    def as_langchain_tool(self) -> BaseTool:
        async def invoke_tool(**kwargs: Any) -> dict[str, Any]:
            args = self.args_schema.model_validate(kwargs)
            return await self.handler(args, ToolContext())

        return StructuredTool.from_function(
            coroutine=invoke_tool,
            name=self.name,
            description=self.description,
            args_schema=self.args_schema,
        )


class ToolRegistry:
    """Single registration surface for internal tools, MCP tools, and subagents."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        if spec.name in self._tools and not replace:
            raise ValueError(f"tool already registered: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list(
        self,
        *,
        allowed: set[str] | None = None,
        read_only: bool | None = None,
    ) -> list[ToolSpec]:
        specs = list(self._tools.values())
        if allowed is not None:
            specs = [spec for spec in specs if spec.name in allowed]
        if read_only is not None:
            specs = [spec for spec in specs if spec.read_only is read_only]
        return specs

    def openai_tools(self, allowed: set[str] | None = None) -> list[BaseTool]:
        return [spec.as_langchain_tool() for spec in sorted(self.list(allowed=allowed), key=lambda spec: spec.name)]

    def resolve_for_run(
        self,
        *,
        mode: str = "normal",
        intent: str = "",
        role: str = "",
        allowed_tools: set[str] | None = None,
    ) -> set[str]:
        """Resolve the visible tool set for one run without rebuilding the registry."""
        candidates = allowed_tools if allowed_tools is not None else set(self._tools)
        resolved: set[str] = set()
        for name in candidates:
            spec = self._tools.get(name)
            if spec is None:
                continue
            if spec.visibility == "always":
                resolved.add(name)
            elif spec.visibility == "mode" and (
                not spec.modes or mode in spec.modes
            ):
                resolved.add(name)
            elif spec.visibility == "intent" and intent in spec.intents:
                resolved.add(name)
            elif spec.visibility == "role" and role in spec.roles:
                resolved.add(name)
        return resolved


tool_registry = ToolRegistry()

