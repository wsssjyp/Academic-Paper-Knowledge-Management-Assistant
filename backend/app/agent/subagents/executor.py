"""One-shot child graph delegation."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.core import AgentRuntime
from app.agent.subagents.checkpoints import NamespaceSaver


class SubagentArgs(BaseModel):
    goal: str = Field(min_length=1, max_length=10_000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=20)


class SubagentExecutor:
    """Create one child graph per delegation and return only its final answer."""

    def __init__(self, parent: AgentRuntime) -> None:
        self.parent = parent

    async def run(self, args: SubagentArgs, context: ToolContext) -> dict:
        inherited = {name for name in context.allowed_tools
                     if (spec := self.parent.tools.get(name)) is not None and spec.remote and spec.read_only}
        allowed = inherited & set(args.allowed_tools) if args.allowed_tools else inherited
        child_run_id = str(uuid5(NAMESPACE_URL, f"{context.run_id}:{context.tool_call_id}:child"))
        namespace = f"subagent:{child_run_id}"
        child = AgentRuntime(
            graph_kind="subagent",
            model=self.parent.model,
            tools=self.parent.tools,
            checkpointer=NamespaceSaver(self.parent.checkpointer, namespace),
            store=self.parent.store,
            events=self.parent.events,
            allowed_tools=allowed,
        )
        result = await child.invoke(
            run_id=child_run_id,
            thread_id=context.thread_id,
            user_id=context.user_id,
            goal=args.goal,
            mode="complex",
            root_run_id=context.root_run_id or context.run_id,
            read_only_scope=True,
            project_id=context.project_id,
            research_options=dict(context.research_options) if context.research_options else None,
        )
        if result.get("__interrupt__"):
            # Read-only children cannot ask for write approval or workspace access.
            raise RuntimeError("Child task interrupted; inspect its persisted namespace")
        return {
            "final_answer": result.get("final_answer"),
            "evidence": result.get("evidence", []),
            "subagent": {"id": child_run_id, "thread_id": context.thread_id,
                "checkpoint_ns": namespace, "status": result.get("control", {}).get("status"),
                "parent_run_id": context.run_id, "tool_call_id": context.tool_call_id},
        }


def register_subagent_tool(
    registry: ToolRegistry,
    executor: SubagentExecutor,
) -> None:
    async def handler(args: SubagentArgs, context: ToolContext) -> dict:
        return await executor.run(args, context)

    registry.register(
        ToolSpec(
            name="delegate_subagent",
            description=(
                "Delegate one bounded read-only research subtask to a child agent."
            ),
            args_schema=SubagentArgs,
            handler=handler,
            read_only=True,
            timeout_seconds=120,
            tags=("subagent",),
        )
    )

