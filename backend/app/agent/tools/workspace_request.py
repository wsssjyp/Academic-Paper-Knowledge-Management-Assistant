"""Root-only control capability: bind a scope, then reuse workspace approval."""
from __future__ import annotations

from typing import Literal

from langgraph.types import interrupt
from pydantic import BaseModel, Field

from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec


class WorkspaceTaskArgs(BaseModel):
    task_type: Literal["analysis", "writing", "compile"]
    target_path: str | None = Field(default=None, max_length=300)
    target_range: dict[str, int] | None = None
    entire_file: bool = False
    shared_write_authorized: bool = False
    attachment_ids: list[str] = Field(default_factory=list, max_length=100)


async def request_workspace_task(args: WorkspaceTaskArgs, context: ToolContext) -> dict:
    if context.read_only_scope or not context.project_id or context.task_authorized:
        raise PermissionError("Only a bound root research run can prepare a workspace task")
    if not settings.sandbox_enabled:
        return {"status": "unavailable", "message": "工作区执行环境尚未启用；可以继续研究讨论和只读材料分析。"}
    missing = None
    if not args.target_path:
        missing = "请明确本次任务的目标文件；写作、编译或分析不会自动猜测文件。"
    elif args.task_type == "writing" and not args.target_range and not args.entire_file:
        missing = "请明确修改的行范围，或者确认修改整个目标文件。"
    if missing:
        information = interrupt({"type": "information_request", "question": missing,
            "questions": [{"question": missing, "suggestion":
                "填写项目中实际存在的文件相对路径，例如 main.tex，请先核对文件列表。" if not args.target_path
                else "填写需要修改的起止行；若需要修改全文，请明确说明整个文件。"}],
            "run_id": context.run_id})
        return {"status": "needs_scope", "information": information,
            "message": "根据用户补充重新调用 request_workspace_task，明确结构化任务范围。"}
    from app.workspaces.service import safe_path
    safe_path(args.target_path, formal=True)
    from app.db import session_scope
    from app.repositories.conversation import conversation_repository
    scope = {"task_type": args.task_type, "target_path": args.target_path,
        "target_range": args.target_range, "attachment_ids": args.attachment_ids}
    if settings.sandbox_user_enabled:
        scope["shared_write_authorized"] = args.shared_write_authorized
    # This marker is derived scope, not a rewrite of the user's immutable input.
    # It lets recovery/cancellation inspect sandbox journals for dynamic tasks.
    async with session_scope() as session:
        run = await conversation_repository.get_run_for_update(session, context.run_id)
        if run is None or run.user_id != context.user_id or run.status != "running":
            raise PermissionError("Workspace request requires an owned running Run")
        if run.input_json.get("project_id") != context.project_id:
            raise PermissionError("Workspace project does not match the Run")
        previous = (run.state_json or {}).get("workspace_task_scope")
        if previous is not None and previous != scope:
            raise ValueError("Workspace task scope is immutable; reject it and start a new request")
        await conversation_repository.update_run(session, context.run_id,
            state={**(run.state_json or {}), "workspace_task_scope": scope})
    from app.agent.middleware.workspace import WorkspaceTaskMiddleware
    state = {"thread_data": {"user_id": context.user_id, "thread_id": context.thread_id},
        "control": {"run_id": context.run_id, "project_id": context.project_id,
            "read_only_scope": False, **scope}}
    updates = await WorkspaceTaskMiddleware().before_agent(state)
    return {"status": "authorized" if updates.get("control", {}).get("task_authorized") else "rejected",
        "runtime_updates": updates}


def register_workspace_request_tool(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(name="request_workspace_task",
        description=("Prepare an explicitly scoped writing, analysis or compile task and pause for user authorization. "
            "Never guess the target file or writing range. This does not accept formal text changes."),
        args_schema=WorkspaceTaskArgs, handler=request_workspace_task,
        timeout_seconds=60, retryable=False, tags=("control",)))
