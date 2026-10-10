"""One-shot child graph delegation."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.core import AgentRuntime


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
        child = AgentRuntime(
            model=self.parent.model,
            tools=self.parent.tools,
            checkpointer=InMemorySaver(),
            allowed_tools=allowed,
        )
        child_run_id = str(uuid5(NAMESPACE_URL, f"{context.run_id}:{context.tool_call_id}:child"))
        result = await child.invoke(
            run_id=child_run_id,
            thread_id=child_run_id,
            user_id=context.user_id,
            goal=args.goal,
            mode="complex",
            root_run_id=context.root_run_id or context.run_id,
            read_only_scope=True,
        )
        return {
            "final_answer": result.get("final_answer"),
            "evidence": result.get("evidence", []),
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

