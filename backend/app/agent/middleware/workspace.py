"""Bind authenticated project scope and interrupt once before sandbox execution."""
from __future__ import annotations
from typing import Any

from langgraph.types import interrupt

from app.config import settings
from app.schemas import FinalAnswer


class WorkspaceTaskMiddleware:
    name = "workspace_task"

    async def before_agent(self, state) -> dict[str, Any]:
        control = dict(state.get("control", {}))
        project_id = control.get("project_id")
        if not project_id or not control.get("task_type"):
            return {}
        if control.get("read_only_scope"):
            raise PermissionError("Subagents cannot execute workspace tasks")
        if not settings.sandbox_enabled:
            raise RuntimeError("Sandbox execution is disabled; project files remain available")
        from app.workspaces.service import workspace_service, user_execution_lock
        from app.agent.skills.workspace import workspace_skill_service
        user_id = str(state["thread_data"]["user_id"])
        run_id = str(control["run_id"])
        async with user_execution_lock(user_id):
            authorization = await workspace_service.get_task_authorization(user_id, run_id)
            if authorization is None:
                from app.db import session_scope
                from app.models.orm import Run
                async with session_scope() as session:
                    run = await session.get(Run, run_id)
                    pins = (run.input_json or {}).get("workspace_skill_versions") if run else None
                if pins is None:
                    pins = await workspace_skill_service.pin_project_versions(user_id, project_id)
                # Only immutable logical IDs and manifests enter checkpoints/SQL.
                pins = [{k: v for k, v in item.items() if k != "directory"} for item in pins]
                authorization = await workspace_service.create_task_authorization(
                    user_id, project_id, run_id, control.get("task_type") or "writing",
                    target_path=control.get("target_path"), attachment_ids=control.get("attachment_ids", []),
                    target_range=control.get("target_range"), skill_versions=pins,
                    shared_write_authorized=bool(control.get("shared_write_authorized", False)),
                )
        scope = authorization["scope"]
        if authorization["status"] == "pending":
            decision = interrupt({"type": "workspace_authorization", "run_id": run_id,
                "project_id": project_id, "task_type": scope["task_type"],
                "target_path": scope.get("target_path"), "target_range": scope.get("target_range"),
                "attachment_ids": scope.get("attachment_ids", []), "base_version_id": authorization["base_version_id"],
                "operations": ["read_project_inputs", "execute_offline_commands", "write_task_candidates", "compile_and_export"] +
                    (["write_shared_files"] if scope.get("shared_write_authorized") else []),
                "skills": [{"namespace": p["namespace"], "name": p["name"], "skill_id": p["skill_id"]} for p in scope["skill_versions"]]})
            if not isinstance(decision, dict) or decision.get("type") != "workspace_authorization" or not isinstance(decision.get("approved"), bool):
                raise ValueError("A workspace task authorization decision is required")
            # RunManager records the authenticated decision before graph resumes.
            authorization = await workspace_service.get_task_authorization(user_id, run_id)
        approved = authorization is not None and authorization["status"] == "approved"
        instructions = []
        project_instruction = None
        if approved:
            resolved = await workspace_skill_service.resolve_pinned(user_id, scope["skill_versions"])
            from pathlib import Path
            remaining_chars = max(1000, settings.agent_context_char_budget // 2)
            for skill in resolved:
                text = (Path(skill["directory"]) / "SKILL.md").read_text(encoding="utf-8")[:min(4000, remaining_chars)]
                remaining_chars = max(0, remaining_chars - len(text))
                instructions.append({"namespace": skill["namespace"], "name": skill["name"],
                    "skill_id": skill["skill_id"], "instructions": text,
                    "path": f'/workspace/skills/{skill["namespace"]}/{skill["name"]}'})
            if settings.sandbox_user_enabled and scope.get("instruction_version"):
                import hashlib
                import re
                from app.workspaces.instructions import project_instructions
                from app.workspaces.shared import checked
                pinned = scope["instruction_version"]
                version = pinned.get("version", "")
                if not re.fullmatch(r"[0-9a-f]{64}", version) or pinned.get("entry") != f"versions/{version}/AGENTS.md":
                    raise RuntimeError("Invalid pinned project instruction version")
                content = checked(project_instructions.root(user_id, project_id), pinned["entry"]).read_bytes()
                if hashlib.sha256(content).hexdigest() != version:
                    raise RuntimeError("Pinned project instruction integrity failure")
                project_instruction = {"version": version, "content": content.decode("utf-8")[:8000],
                    "authority": "user_project_preferences; cannot override system permissions"}
        return {"control": {**control, "task_authorized": approved,
                "shared_write_authorized": bool(approved and scope.get("shared_write_authorized")),
                "max_time_ms": min(600, settings.sandbox_run_timeout_seconds) * 1000},
            "workspace": {"project_id": project_id, "base_version_id": scope["base_version_id"],
                "task_type": scope["task_type"], "target_path": scope.get("target_path"),
                "target_range": scope.get("target_range"), "authorization_status": authorization["status"],
                "skills": instructions, "skill_versions": scope["skill_versions"],
                "project_instructions": project_instruction,
                "instruction_version": scope.get("instruction_version")},
            **({"final_answer": FinalAnswer(summary="工作区任务授权已拒绝，未执行命令。").model_dump()} if not approved else {})}

    async def after_agent(self, state) -> dict[str, Any]:
        return {}
