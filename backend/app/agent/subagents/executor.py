"""One-shot child graph delegation."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.core import AgentRuntime
from app.agent.subagents.checkpoints import NamespaceSaver, FencedNamespaceSaver


class SubagentArgs(BaseModel):
    goal: str = Field(min_length=1, max_length=10_000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=20)


class SubagentExecutor:
    """Create one child graph per delegation and return only its final answer."""

    def __init__(self, parent: AgentRuntime, scheduler=None) -> None:
        self.parent = parent
        self.scheduler = scheduler

    async def run(self, args: SubagentArgs, context: ToolContext) -> dict:
        inherited = {name for name in context.allowed_tools
                     if (spec := self.parent.tools.get(name)) is not None and spec.remote and spec.read_only}
        allowed = inherited & set(args.allowed_tools) if args.allowed_tools else inherited
        if self.scheduler is not None and context.task_authorized:
            scoped = {"file_read", "file_write", "file_list", "file_search", "sandbox_execute"} & set(context.allowed_tools)
            allowed |= scoped & set(args.allowed_tools) if args.allowed_tools else scoped
        child_run_id = str(uuid5(NAMESPACE_URL, f"{context.run_id}:{context.tool_call_id}:child"))
        namespace = f"subagent:{child_run_id}"
        if self.scheduler is not None:
            if context.read_only_scope or context.root_run_id and context.root_run_id != context.run_id:
                raise ValueError("Child agents cannot delegate")
            if not context.tool_call_id:
                raise ValueError("Persistent dispatch requires a tool-call ID")
            child = await self.scheduler.dispatch({
                "id": child_run_id, "parent_run_id": context.run_id,
                "tool_call_id": context.tool_call_id, "user_id": context.user_id,
                "project_id": context.project_id, "thread_id": context.thread_id,
                "checkpoint_ns": namespace, "output_dir": f"/tasks/{context.run_id}/{child_run_id}/output",
                "status": "queued", "result": {}, "attempts": 0,
                "payload": {"goal": args.goal, "allowed_tools": sorted(allowed),
                    "may_mutate": bool(allowed & {"file_write", "sandbox_execute"}),
                    "research_options": dict(context.research_options),
                    "authorization": {"task_authorized": context.task_authorized,
                        "task_type": context.task_type, "target_path": context.target_path},
                    "instruction_version": context.instruction_version,
                    "skill_versions": list(context.skill_versions)},
            })
            return {"subagent": child}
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

    async def execute_persisted(self, record):
        """Resume only read-only child capabilities; no unsafe command replay."""
        payload = record["payload"]
        allowed = {name for name in payload["allowed_tools"]
            if (spec := self.parent.tools.get(name)) is not None and
                ((spec.read_only and spec.remote) or name in {"file_read", "file_write", "file_list", "file_search", "sandbox_execute"})}
        tools = self.parent.tools
        if "sandbox_execute" in allowed:
            # The legacy root command tool checks a root Run authorization. This
            # child variant relies on child_task's inherited persisted scope.
            from dataclasses import replace
            from app.agent.sandbox import sandbox_manager
            tools = ToolRegistry()
            for spec in self.parent.tools.list():
                tools.register(spec)
            async def command(args, context):
                result = await sandbox_manager.proxy(context).aexecute(args.command, timeout=args.timeout_seconds)
                return {"output": result.output, "exit_code": result.exit_code, "truncated": result.truncated}
            tools.register(replace(tools.get("sandbox_execute"), handler=command), replace=True)
        async def validate_lease():
            return await self.scheduler.repository.heartbeat(record["id"], record["lease_token"])
        child = AgentRuntime(graph_kind="subagent", model=self.parent.model,
            tools=tools, checkpointer=FencedNamespaceSaver(self.parent.checkpointer, record["checkpoint_ns"], validate_lease),
            store=self.parent.store, events=SubtaskEventSink(self.parent.events, record), allowed_tools=allowed)
        result = await child.invoke(run_id=record["id"], thread_id=record["thread_id"],
            user_id=record["user_id"], project_id=record["project_id"], goal=payload["goal"],
            mode="complex", root_run_id=record["parent_run_id"], read_only_scope=not payload.get("authorization", {}).get("task_authorized", False),
            task_type=payload.get("authorization", {}).get("task_type"),
            subtask_scope={"subtask_id": record["id"], "task_group_id": record["parent_run_id"],
                "output_dir": record["output_dir"], "task_authorized": payload.get("authorization", {}).get("task_authorized", False),
                "subtask_lease_token": record["lease_token"],
                "skill_versions": payload.get("skill_versions", []),
                "instruction_version": payload.get("instruction_version"), "shared_write_authorized": False},
            research_options=payload.get("research_options"))
        if result.get("__interrupt__"):
            raise RuntimeError("Read-only child interrupted; requires parent review")
        return {"final_answer": result.get("final_answer"), "evidence": result.get("evidence", [])}


class SubtaskEventSink:
    def __init__(self, sink, record):
        self.sink, self.record = sink, record

    async def emit(self, event_type, payload):
        from app.agent.runtime.run_manager import DatabaseEventSink
        await DatabaseEventSink(self.record["parent_run_id"]).emit("subtask." + event_type,
            {**payload, "subtask_id": self.record["id"], "task_group_id": self.record["parent_run_id"],
             "event_key": f"{self.record['id']}:{payload.get('event_key', event_type)}"})


class SubtaskQueryArgs(BaseModel):
    subtask_id: str | None = None
    timeout_seconds: float = Field(default=10, ge=0, le=30)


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
    if executor.scheduler is not None:
        async def query(args, context):
            rows = await executor.scheduler.list(context.run_id)
            return {"subtasks": [row for row in rows if not args.subtask_id or row["id"] == args.subtask_id]}

        async def wait(args, context):
            return {"subtasks": await executor.scheduler.wait(context.run_id, args.timeout_seconds, args.subtask_id)}

        async def cancel(args, context):
            return {"subtasks": await executor.scheduler.cancel(context.run_id, args.subtask_id)}

        for name, handler in (("query_subagents", query), ("wait_subagents", wait), ("cancel_subagent", cancel)):
            registry.register(ToolSpec(name=name, description="Inspect, wait for, or cancel this Run's child tasks.",
                args_schema=SubtaskQueryArgs, handler=handler, read_only=True, idempotent=True,
                timeout_seconds=35, tags=("subagent",)))

