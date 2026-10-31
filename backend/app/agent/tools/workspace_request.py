"""Root-only control capability: bind a scope, then reuse workspace approval."""
from __future__ import annotations

from typing import Literal

from langgraph.types import interrupt
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, Field
from fastapi import HTTPException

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
    if not args.target_path and args.task_type != "compile":
        missing = "请明确本次任务的目标文件；写作、编译或分析不会自动猜测文件。"
    elif args.task_type == "writing" and not args.target_range and not args.entire_file:
        missing = "请明确修改的行范围，或者确认修改整个目标文件。"
    if missing:
        information = interrupt({"type": "information_request", "question": missing,
            "questions": [{"question": missing, "suggestion":
                "填写项目文件列表中实际存在的相对路径。" if not args.target_path
                else "填写需要修改的起止行；若需要修改全文，请明确说明整个文件。"}],
            "run_id": context.run_id})
        return {"status": "needs_scope", "information": information,
            "message": "根据用户补充重新调用 request_workspace_task，明确结构化任务范围。"}
    from app.workspaces.service import safe_path
    if args.target_path:
        safe_path(args.target_path, formal=True)
    from app.db import session_scope
    from app.repositories.conversation import conversation_repository
    from app.models.workspace import WorkspaceTaskAuthorization
    # This marker is derived scope, not a rewrite of the user's immutable input.
    # It lets recovery/cancellation inspect sandbox journals for dynamic tasks.
    async with session_scope() as session:
        run = await conversation_repository.get_run_for_update(session, context.run_id)
        if run is None or run.user_id != context.user_id or run.status != "running":
            raise PermissionError("Workspace request requires an owned running Run")
        if run.input_json.get("project_id") != context.project_id:
            raise PermissionError("Workspace project does not match the Run")
        if args.task_type == "compile":
            from app.workspaces.draft_memory import load_draft
            draft = await load_draft(session, context.user_id, context.project_id,
                run.input_json.get("draft_revision"))
            target = args.target_path or draft["main_file"]
            if not target or target not in draft["files"] or not target.lower().endswith(".tex"):
                return {"status": "invalid_target", "requested_target": args.target_path,
                    "main_file": draft["main_file"], "draft_revision": draft["revision"],
                    "tex_files": sorted(p for p in draft["files"] if p.lower().endswith(".tex"))[:50],
                    "message": "编译目标不在固定草稿中，尚未创建授权。请核对主文件后重新请求，不要猜测文件名。"}
            safe_path(target, formal=True)
            args = args.model_copy(update={"target_path": target})
        scope = {"task_type": args.task_type, "target_path": args.target_path,
            "target_range": args.target_range, "attachment_ids": args.attachment_ids}
        if settings.sandbox_user_enabled:
            scope["shared_write_authorized"] = args.shared_write_authorized
        previous = (run.state_json or {}).get("workspace_task_scope")
        if previous is not None and previous != scope:
            authorization = await session.get(WorkspaceTaskAuthorization, context.run_id)
            if authorization is not None:
                raise ValueError("Workspace task scope is immutable; reject it and start a new request")
            # No durable authorization means preparation never granted execution.
            # Recover an orphan marker; never mutate a real approval binding.
            history = list((run.state_json or {}).get('workspace_scope_history', []))
            history.append({'scope': previous, 'reason': 'preparation_without_authorization'})
            run.state_json = {**(run.state_json or {}), 'workspace_scope_history': history[-20:]}
        await conversation_repository.update_run(session, context.run_id,
            state={**(run.state_json or {}), "workspace_task_scope": scope})
    from app.agent.middleware.workspace import WorkspaceTaskMiddleware
    state = {"thread_data": {"user_id": context.user_id, "thread_id": context.thread_id},
        "control": {"run_id": context.run_id, "project_id": context.project_id,
            "read_only_scope": False, **scope}}
    try:
        updates = await WorkspaceTaskMiddleware().before_agent(state)
    except GraphBubbleUp:
        raise
    except Exception as exc:
        # On a failed preflight, clear only the uncommitted marker and preserve
        # audit history, so another request cannot inherit a phantom approval.
        async with session_scope() as session:
            run = await conversation_repository.get_run_for_update(session, context.run_id)
            if run is not None and run.user_id == context.user_id:
                authorization = await session.get(WorkspaceTaskAuthorization, context.run_id)
                if authorization is None and (run.state_json or {}).get('workspace_task_scope') == scope:
                    saved = dict(run.state_json or {})
                    saved.pop('workspace_task_scope', None)
                    history = list(saved.get('workspace_scope_history', []))
                    history.append({'scope': scope, 'reason': 'preparation_failed', 'error_type': type(exc).__name__})
                    await conversation_repository.update_run(session, context.run_id,
                        state={**saved, 'workspace_scope_history': history[-20:]})
        if isinstance(exc, HTTPException):
            from app.schemas import FinalAnswer
            return {'status': 'preparation_failed', 'runtime_updates': {'final_answer': FinalAnswer(
                summary=f'工作区任务准备失败（{exc.status_code}）：{exc.detail}。请处理所选输入后重新发起请求。').model_dump()}}
        raise
    return {"status": "authorized" if updates.get("control", {}).get("task_authorized") else "rejected",
        "runtime_updates": updates}


def register_workspace_request_tool(registry: ToolRegistry) -> None:
    registry.register(ToolSpec(name="request_workspace_task",
        description=("Prepare an explicitly scoped writing, analysis or compile task and pause for user authorization. "
            "For compilation, omit target_path to use the pinned draft's configured main file. "
            "Never guess a filename or writing range. This does not accept formal text changes."),
        args_schema=WorkspaceTaskArgs, handler=request_workspace_task,
        timeout_seconds=60, retryable=False, tags=("control",)))
