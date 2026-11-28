"""One-shot child graph delegation."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import json
from collections import OrderedDict
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.agent.runtime.core import AgentRuntime
from app.agent.subagents.checkpoints import NamespaceSaver, FencedNamespaceSaver
from app.agent.subagents.roles import Role, role_tools, TaskPlan, accepted_children, validate_handoff, SubtaskControlError
from app.agent.state.definitions import subtask_recovery_metadata, SUBTASK_TERMINAL
from app.agent.skills.managed import pin_skills, read_pinned_skill, validate_skill_pins


class SubagentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=10_000)
    allowed_tools: list[str] = Field(default_factory=list, max_length=20)
    role: Role | None = None
    context: str = Field(default="", max_length=20_000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=20)
    skill_names: list[str] = Field(default_factory=list, max_length=4)
    source_subtask_ids: list[str] = Field(default_factory=list, max_length=20)
    memory_entry_ids: list[str] = Field(default_factory=list, max_length=12)
    intent_task_ids: list[str] = Field(default_factory=list, max_length=12)
    replaces_subtask_id: str | None = Field(default=None, min_length=1, max_length=100)


class SubagentExecutor:
    """Create one child graph per delegation and return only its final answer."""

    def __init__(self, parent: AgentRuntime, scheduler=None) -> None:
        self.parent = parent
        self.scheduler = scheduler

    async def run(self, args: SubagentArgs, context: ToolContext) -> dict:
        if context.collaboration_policy or args.role:
            return await self._run_specialist(args, context)
        return await self._run_legacy(args, context)

    async def _run_specialist(self, args: SubagentArgs, context: ToolContext) -> dict:
        if context.subtask_id or context.read_only_scope or context.root_run_id and context.root_run_id != context.run_id:
            raise ValueError("Child agents cannot delegate")
        if not args.role or not args.acceptance_criteria or not args.context.strip():
            raise ValueError("Specialist dispatch requires role, context and acceptance criteria")
        if not context.tool_call_id or self.scheduler is None:
            raise ValueError("Specialist dispatch requires a persistent scheduler and tool-call ID")
        child_id = str(uuid5(NAMESPACE_URL, f"{context.run_id}:{context.tool_call_id}:child"))
        # Replay resolves the original immutable release, never the current catalog.
        for existing in await self.scheduler.repository.list(context.run_id):
            if existing["id"] == child_id:
                previous_args = dict(existing["payload"].get("dispatch_args") or {})
                previous_args.setdefault("memory_entry_ids", [])
                previous_args.setdefault("intent_task_ids", [])
                previous_args.setdefault("replaces_subtask_id", None)
                if (existing.get("user_id") != context.user_id or existing.get("project_id") != context.project_id
                        or previous_args != args.model_dump()):
                    raise ValueError("Subtask dispatch identity was reused with different arguments")
                return {"subagent": model_subtask(self.scheduler.public(existing))}
        pins = pin_skills(args.role, args.skill_names)
        candidates = set(context.delegable_tools)
        allowed = role_tools(args.role, candidates)
        from app.agent.intent.contracts import restrict_tools
        allowed = restrict_tools(allowed, context.intent_constraints)
        if not context.task_authorized:
            allowed -= {"file_read", "file_list", "file_search", "file_write"}
        if args.allowed_tools:
            allowed &= set(args.allowed_tools)
        allowed.add("read_subagent_skill")
        allowed.add("read_subagent_output")
        from app.agent.intent.contracts import CONTRACTS
        tasks = (context.intent_decision or {}).get("tasks", [])
        matching = {task["id"]: task for task in tasks
                    if task.get("intent") in CONTRACTS and CONTRACTS[task["intent"]][1] == args.role}
        task_ids = list(args.intent_task_ids)
        if not task_ids and matching:
            if len(matching) != 1:
                raise SubtaskControlError("Specify intent_task_ids: multiple governed tasks match this role", field="intent_task_ids")
            task_ids = list(matching)
        if len(set(task_ids)) != len(task_ids) or any(identifier not in matching for identifier in task_ids):
            raise SubtaskControlError("intent_task_ids must uniquely reference current tasks of this role", field="intent_task_ids")
        if tasks and not task_ids:
            raise SubtaskControlError("This role has no task in the current intent revision", field="intent_task_ids")
        required = set()
        for identifier in task_ids:
            task = matching[identifier]
            if task["intent"] == "retrieve_sources":
                required |= {"paper_search", "search_chunks"}
            elif task["intent"] in {"read_sources", "analyze_sources", "interpret_results"}:
                refs = task.get("slots", {}).get("source_refs", [])
                if any(ref.startswith("material:") or ref in context.research_options.get("selected_material_ids", []) for ref in refs):
                    required.add("project_material_read")
                if any(ref.startswith("paper:") or ref in context.research_options.get("selected_paper_ids", []) for ref in refs):
                    required.add("paper_read")
        if missing := required - allowed:
            raise SubtaskControlError("Missing required tools: " + ", ".join(sorted(missing))
                + ". Keep the required tools within authorized role capabilities; context_search searches conversation history, not the paper library.", field="allowed_tools")
        from app.config import settings
        from app.agent.subagents.crosspaper import TOOL_NAME
        if (settings.crosspaper_evidence_enabled and args.role == "researcher"
                and "search_chunks" in allowed and TOOL_NAME in candidates):
            allowed.add(TOOL_NAME)
        rows = await self.scheduler.list(context.run_id)
        accepted = {row["id"]: row for row in accepted_children(rows)}
        if any(identifier not in accepted for identifier in args.source_subtask_ids):
            raise ValueError("Only accepted subtasks of this Run may supply downstream context")
        sources = [accepted[identifier] for identifier in args.source_subtask_ids]
        evidence = list(context.input_evidence)
        for source in sources:
            evidence.extend(source.get("result", {}).get("evidence", []))
        evidence = list({str(item["id"]): item for item in evidence if item.get("id")}.values())
        child_id = str(uuid5(NAMESPACE_URL, f"{context.run_id}:{context.tool_call_id}:child"))
        memory_references = []
        if args.memory_entry_ids:
            from app.db import session_scope
            from app.models.orm import Run
            async with session_scope() as session:
                parent_run = await session.get(Run, context.run_id)
                if parent_run is None or parent_run.user_id != context.user_id or parent_run.input_json.get("project_id") != context.project_id:
                    raise PermissionError("Memory delegation parent mismatch")
                available = {ref["id"]: ref for ref in (parent_run.state_json or {}).get("memory_selection", {}).get("references", [])}
            if any(identifier not in available for identifier in args.memory_entry_ids):
                raise PermissionError("Delegate only task-relevant memory selected in this Run")
            memory_references = [available[identifier] for identifier in args.memory_entry_ids]
        record = {
            "id": child_id, "parent_run_id": context.run_id, "tool_call_id": context.tool_call_id,
            "user_id": context.user_id, "project_id": context.project_id, "thread_id": context.thread_id,
            "checkpoint_ns": f"subagent:{child_id}", "output_dir": f"/tasks/{context.run_id}/{child_id}/output",
            "status": "queued", "result": {}, "attempts": 0,
            "payload": {"execution_policy": getattr(context, "execution_policy", None),
                "crosspaper_strategy": context.crosspaper_strategy,
                **({"user_question": context.research_question}
                   if args.role == "researcher" and context.research_question else {}),
                "role": args.role, "goal": args.goal, "context": args.context,
                "memory_references": memory_references,
                "intent_constraints": context.intent_constraints,
                "intent_revision": context.intent_revision,
                "intent_task_ids": task_ids, "replaces_subtask_id": args.replaces_subtask_id,
                "acceptance_criteria": args.acceptance_criteria, "skill_pins": pins,
                "allowed_tools": sorted(allowed), "may_mutate": "file_write" in allowed,
                "input_evidence": evidence, "source_subtask_ids": args.source_subtask_ids,
                "source_handoffs": [{"subtask_id": source["id"],
                    **{key: value for key, value in source.get("result", {}).get("handoff", {}).items() if key != "deliverables"},
                    "deliverables": [{**{key: value for key, value in item.items() if key != "content"},
                        "content": item.get("content", "") if len(item.get("content", "")) <= 2000 else "",
                        "read_with": "read_subagent_output", "deliverable_index": index,
                        "total_chars": len(item.get("content", ""))}
                        for index, item in enumerate(source.get("result", {}).get("handoff", {}).get("deliverables", []))]}
                    for source in sources],
                "research_options": {**context.research_options, "allow_external_search": False},
                "authorization": {"task_authorized": context.task_authorized,
                    "task_type": context.task_type, "target_path": context.target_path},
                "instruction_version": context.instruction_version, "skill_versions": list(context.skill_versions),
                "revision_round": 0, "dispatch_args": args.model_dump()},
        }
        try:
            metadata = subtask_recovery_metadata(record, await self.scheduler.repository.list(context.run_id))
        except ValueError as exc:
            raise SubtaskControlError(str(exc), field="replaces_subtask_id") from exc
        record["payload"].update(metadata)
        child = await self.scheduler.dispatch(record)
        return {"subagent": model_subtask(child)}

    async def _run_legacy(self, args: SubagentArgs, context: ToolContext) -> dict:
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
                    "intent_constraints": context.intent_constraints,
                    "may_mutate": bool(allowed & {"file_write", "sandbox_execute"}),
                    "research_options": dict(context.research_options),
                    "authorization": {"task_authorized": context.task_authorized,
                        "task_type": context.task_type, "target_path": context.target_path},
                    "instruction_version": context.instruction_version,
                    "skill_versions": list(context.skill_versions)},
            })
            return {"subagent": model_subtask(child)}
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
            subtask_scope={"intent_constraints": context.intent_constraints},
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
        if record["payload"].get("role"):
            return await self._execute_specialist(record)
        if record["payload"].get("may_mutate"):
            raise RuntimeError("Legacy mutating child requires reconciliation; no automatic replay")
        return await self._execute_legacy(record)

    async def _execute_specialist(self, record):
        payload = dict(record["payload"])
        if payload.get("execution_policy"):
            from app.db import session_scope
            from app.models.orm import Run
            async with session_scope() as session:
                root = await session.get(Run, record["parent_run_id"])
                if root is None or root.user_id != record["user_id"]:
                    raise PermissionError("Budget root ownership mismatch")
                payload["execution_policy"] = root.input_json.get("execution_policy")
                if not payload["execution_policy"]:
                    raise PermissionError("Persisted task lost its budget authority")
        role, pins = payload["role"], payload["skill_pins"]
        validate_skill_pins(role, pins)
        allowed = role_tools(role, set(payload["allowed_tools"]))
        if allowed != set(payload["allowed_tools"]):
            raise PermissionError("Persisted specialist capabilities exceed role policy")
        authorized = bool(payload.get("authorization", {}).get("task_authorized"))
        if not authorized and allowed & {"file_read", "file_list", "file_search", "file_write"}:
            raise PermissionError("Persisted file capabilities require workspace authorization")
        async def validate_lease():
            return await self.scheduler.repository.heartbeat(record["id"], record["lease_token"])
        child = AgentRuntime(graph_kind="subagent", model=self.parent.model, tools=self.parent.tools,
            checkpointer=FencedNamespaceSaver(self.parent.checkpointer, record["checkpoint_ns"], validate_lease),
            store=self.parent.store, events=SubtaskEventSink(self.parent.events, record), allowed_tools=allowed)
        goal = json.dumps({"goal": payload["goal"], "context": payload["context"],
            **({"user_question": payload["user_question"]} if payload.get("user_question") else {}),
            "acceptance_criteria": payload["acceptance_criteria"], "accepted_inputs": payload.get("source_handoffs", []),
            **({"required_evidence_plan": payload["crosspaper_required_plan"]} if payload.get("crosspaper_required_plan") else {}),
            "review_feedback": payload.get("review_feedback", [])}, ensure_ascii=False)
        from app.services.crosspaper_evidence import RECOVERED_RUN_STRATEGIES
        if (role == "researcher" and payload.get("crosspaper_strategy") in RECOVERED_RUN_STRATEGIES
                and payload.get("user_question") and not payload.get("research_options", {}).get("selected_material_ids")):
            goal = json.dumps({"user_question": payload["user_question"],
                "required_evidence_plan": payload.get("crosspaper_required_plan"),
                "accepted_inputs": payload.get("source_handoffs", []),
                "review_feedback": payload.get("review_feedback", [])}, ensure_ascii=False)
        from app.agent.memory.runtime import child_memory
        inherited_memory = (await child_memory(record["user_id"], record["project_id"], payload["memory_references"])
            if payload.get("memory_references") else {})
        result = await child.invoke(run_id=record["id"], thread_id=record["thread_id"], user_id=record["user_id"],
            memory=inherited_memory,
            project_id=record["project_id"], goal=goal, mode="complex", root_run_id=record["parent_run_id"],
            read_only_scope=not authorized, task_type=payload.get("authorization", {}).get("task_type"),
            subtask_scope={"subtask_id": record["id"], "task_group_id": record["parent_run_id"],
                "output_dir": record["output_dir"], "task_authorized": authorized,
                "subtask_lease_token": record["lease_token"], "specialist_role": role,
                "execution_policy": payload.get("execution_policy"),
                "crosspaper_strategy": payload.get("crosspaper_strategy"),
                "research_question": payload.get("user_question"),
                "crosspaper_required_plan": payload.get("crosspaper_required_plan"),
                "skill_pins": pins, "input_evidence": payload.get("input_evidence", []),
                "source_subtask_ids": payload.get("source_subtask_ids", []),
                "skill_versions": payload.get("skill_versions", []),
                "instruction_version": payload.get("instruction_version"), "shared_write_authorized": False,
                "intent_constraints": payload.get("intent_constraints", {})},
            research_options=payload.get("research_options"))
        if result.get("__interrupt__"):
            raise RuntimeError("Child needs input; return a needs_input handoff to the parent")
        handoff = validate_handoff(result.get("final_answer", {}).get("handoff", {}), role=role,
            evidence=result.get("evidence", []), output_dir=record["output_dir"])
        # Only evidence actually referenced by the validated handoff is handed downstream.
        evidence = [item for item in result.get("evidence", []) if item.get("id") in handoff["evidence_ids"]]
        from app.agent.subagents.crosspaper import collected_result
        collection = collected_result(result.get("receipts", [])) if role == "researcher" else None
        return {"handoff": handoff, "evidence": evidence,
                **({"crosspaper_review": {"coverage": collection["coverage"], "stop_reason": collection["stop_reason"]}}
                   if collection is not None else {}),
                **({"crosspaper_plan": collection["plan"]} if collection and collection.get("plan") else {})}

    async def _execute_legacy(self, record):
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
                "instruction_version": payload.get("instruction_version"), "shared_write_authorized": False,
                "intent_constraints": payload.get("intent_constraints", {})},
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
             "role": self.record.get("payload", {}).get("role"),
             "event_key": f"{self.record['id']}:{payload.get('event_key', event_type)}"})


class SubtaskQueryArgs(BaseModel):
    subtask_id: str | None = None
    timeout_seconds: float = Field(default=10, ge=0, le=30)


class SkillReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    path: str = Field(default="SKILL.md", max_length=200)


class ReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    subtask_id: str = Field(min_length=1, max_length=100)
    decision: Literal["accepted", "revision_requested", "blocked"]
    reason: str = Field(min_length=1, max_length=4000)
    unresolved_need_ids: list[int] = Field(default_factory=list, max_length=8,
        description="Original coverage need numbers for a revision that repairs a concrete evidence problem.")


class OutputReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subtask_id: str = Field(min_length=1, max_length=100)
    deliverable_index: int = Field(default=0, ge=0, le=29)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=3000, ge=1, le=6000)


class CandidateSaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subtask_id: str = Field(min_length=1, max_length=100)
    deliverable_index: int = Field(default=0, ge=0, le=29)
    path: str = Field(min_length=1, max_length=300)
    source_ids: list[str] = Field(default_factory=list, max_length=200)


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
                "Delegate a bounded task to researcher (internal evidence), writer (candidate), or experimenter (read-only design/interpretation). Specify role, context, acceptance_criteria, skill_names; source_subtask_ids must be accepted. Specify intent_task_ids when the role has multiple tasks. Retrieval requires paper_search and search_chunks, never context_search as a library substitute. To recover a closed failed attempt use replaces_subtask_id; combined recovery/revision limit is two."
            ),
            args_schema=SubagentArgs,
            handler=handler,
            read_only=True,
            timeout_seconds=120,
            tags=("subagent",),
        )
    )
    async def load_skill(args: SkillReadArgs, context: ToolContext):
        if not context.specialist_role or not context.subtask_id:
            raise PermissionError("Managed skills are loaded only inside their specialist task")
        validate_skill_pins(context.specialist_role, context.skill_pins)
        names = sorted(pin["name"] for pin in context.skill_pins)
        if args.name not in names:
            raise SubtaskControlError("Use a pinned skill name: " + ", ".join(names)
                + "; references/handoff.md is a path within that skill, not a separate skill name", field="name")
        return read_pinned_skill(context.skill_pins, args.name, args.path)

    registry.register(ToolSpec(name="read_subagent_skill", description="Read one selected immutable specialist skill file, SKILL.md or references/handoff.md.",
        args_schema=SkillReadArgs, handler=load_skill, read_only=True, idempotent=True))

    async def plan(args: TaskPlan, context: ToolContext):
        if context.subtask_id or context.read_only_scope:
            raise PermissionError("Only the main Agent plans the user task")
        from app.agent.intent.contracts import validate_plan
        validate_plan(args.model_dump(), context.intent_decision)
        return {"plan": args.model_dump()}

    registry.register(ToolSpec(name="plan_research_task", description="Record the goal, task_kind and required specialist roles before dispatch. conversation/execution need no professional work; research/writing/experiment/mixed require their roles.",
        args_schema=TaskPlan, handler=plan, read_only=True, tags=("subagent",)))
    if executor.scheduler is not None:
        async def output_row(identifier, context):
            parent_id = context.root_run_id or context.run_id
            rows = await executor.scheduler.list(parent_id)
            row = next((item for item in rows if item["id"] == identifier), None)
            if row is None:
                raise SubtaskControlError("Subtask is outside this Run")
            if context.subtask_id and (identifier not in context.source_subtask_ids or row not in accepted_children(rows)):
                raise PermissionError("Children may read only parent-assigned accepted outputs")
            if row["status"] != "completed":
                raise SubtaskControlError("Subtask has no completed output; inspect query_subagents and block unsuccessful tasks")
            return row

        def deliverable(row, index):
            items = row.get("result", {}).get("handoff", {}).get("deliverables", [])
            if index >= len(items):
                raise SubtaskControlError("Deliverable does not exist; inspect deliverables before reading", field="deliverable_index")
            return items[index]

        async def read_output(args, context):
            row = await output_row(args.subtask_id, context)
            item = deliverable(row, args.deliverable_index)
            content = item.get("content", "")
            end = min(len(content), args.offset + args.limit)
            return {"subtask_id": args.subtask_id, "deliverable_index": args.deliverable_index,
                "title": item.get("title"), "kind": item.get("kind"), "content": content[args.offset:end],
                "offset": args.offset, "next_offset": end if end < len(content) else None,
                "total_chars": len(content), "reference_data": True}

        registry.register(ToolSpec(name="read_subagent_output", description="Read a bounded page of a completed deliverable. Main Agent may inspect pending reviews; children may read only assigned accepted source_subtask_ids.",
            args_schema=OutputReadArgs, handler=read_output, read_only=True, idempotent=True))

        async def save_candidate(args, context):
            if context.subtask_id or context.read_only_scope:
                raise PermissionError("Only the main Agent integrates reviewed candidates")
            if not context.task_authorized or not context.project_id:
                raise PermissionError("Workspace authorization is required to save a candidate")
            row = await output_row(args.subtask_id, context)
            if row.get("role") != "writer" or row.get("review", {}).get("status") != "accepted":
                raise PermissionError("Candidate requires an accepted writer handoff")
            item = deliverable(row, args.deliverable_index)
            if item.get("kind") != "candidate" or not item.get("content"):
                raise ValueError("Only full candidate content can be saved, not a raw patch")
            spec = registry.get("workspace_write_candidate")
            if spec is None:
                raise RuntimeError("Workspace candidate tool is unavailable")
            payload = spec.args_schema.model_validate({"path": args.path, "content": item["content"],
                "source_ids": args.source_ids, "missing_facts": row["result"]["handoff"].get("gaps", [])})
            return await spec.handler(payload, context)

        registry.register(ToolSpec(name="save_reviewed_candidate", description="Save an accepted writer's full candidate by subtask ID/index into the authorized target file. Does not accept formal text; no copying content through the model.",
            args_schema=CandidateSaveArgs, handler=save_candidate, read_only=False, timeout_seconds=60,
            tags=("workspace",), retryable=False))

        terminal_observations: OrderedDict[tuple[str, str | None], tuple] = OrderedDict()

        def observation(rows):
            pending = [row["id"] for row in rows if row["status"] in SUBTASK_TERMINAL
                       and row.get("review", {}).get("status", "pending") == "pending"]
            active = [row["id"] for row in rows if row["status"] not in SUBTASK_TERMINAL]
            return {"subtasks": [model_subtask(row) for row in rows], "pending_review_ids": pending,
                    "next_actions": (["review_subagent"] if pending else [])
                        + (["wait_subagents"] if active else ["integrate_accepted_results_or_explain_blockers"])}

        async def query(args, context):
            rows = await executor.scheduler.list(context.run_id)
            selected = [row for row in rows if not args.subtask_id or row["id"] == args.subtask_id]
            if args.subtask_id and not selected:
                raise SubtaskControlError("Subtask is outside this Run")
            return observation(selected)

        async def wait(args, context):
            from app.agent.state.definitions import research_wait_enabled, RESEARCH_WAIT_SECONDS
            wait_control = {"crosspaper_strategy": context.crosspaper_strategy}
            if research_wait_enabled(wait_control):
                rows = await executor.scheduler.wait(context.run_id, RESEARCH_WAIT_SECONDS, args.subtask_id, until_review=True)
            else:
                rows = await executor.scheduler.wait(context.run_id, args.timeout_seconds, args.subtask_id)
            if not rows:
                raise SubtaskControlError("No matching subtasks; delegate work before waiting")
            if all(row["status"] in SUBTASK_TERMINAL for row in rows):
                key = (context.run_id, args.subtask_id)
                signature = tuple(sorted((row["id"], row["status"], row.get("review", {}).get("status", "pending")) for row in rows))
                if terminal_observations.get(key) == signature:
                    raise SubtaskControlError("These subtasks are terminal; call review_subagent/read_subagent_output or integrate accepted results instead of waiting again")
                terminal_observations[key] = signature
                terminal_observations.move_to_end(key)
                if len(terminal_observations) > 1024:
                    terminal_observations.popitem(last=False)
            return observation(rows)

        async def cancel(args, context):
            return observation(await executor.scheduler.cancel(context.run_id, args.subtask_id))

        async def review(args: ReviewArgs, context: ToolContext):
            if context.subtask_id or context.read_only_scope:
                raise PermissionError("Only the main Agent reviews child output")
            if not context.tool_call_id:
                raise ValueError("Persistent reviews require a tool-call ID")
            scope = {"unresolved_need_ids": args.unresolved_need_ids} if args.unresolved_need_ids else {}
            row = await executor.scheduler.review(context.run_id, args.subtask_id, args.decision, args.reason,
                                                  context.tool_call_id, **scope)
            return {"subagent": model_subtask(row), "evidence": row.get("result", {}).get("evidence", []) if args.decision == "accepted" else []}

        registry.register(ToolSpec(name="review_subagent", description="Review a finished task with a specific reason: accepted, revision_requested (max two), or blocked. Missing input is blocked, never automatically retried.",
            args_schema=ReviewArgs, handler=review, read_only=True, tags=("subagent",)))

        for name, handler in (("query_subagents", query), ("wait_subagents", wait), ("cancel_subagent", cancel)):
            registry.register(ToolSpec(name=name, description="Inspect, wait for, or cancel this Run's child tasks.",
                args_schema=SubtaskQueryArgs, handler=handler, read_only=True, idempotent=True,
                cache_results=False,
                timeout_seconds=35, tags=("subagent",)))



def model_subtask(row):
    """Bounded model view; durable rows retain full results for governed reads."""
    result = row.get("result") or {}
    handoff = result.get("handoff") or {}
    review = row.get("review") or result.get("review") or {"status": "pending"}
    terminal = row.get("status") in SUBTASK_TERMINAL
    successful = row.get("status") == "completed" and handoff.get("status") != "needs_input"
    pending = review.get("status", "pending") == "pending"
    output = {key: row.get(key) for key in ("id", "status", "role", "intent_revision", "intent_task_ids",
              "replaces_subtask_id", "lineage_id", "recovery_count", "output_dir")}
    output.update(review={key: review.get(key) for key in ("status", "round", "revision_id")},
        handoff_status=handoff.get("status"), summary=str(handoff.get("summary", ""))[:1000],
        gaps=[str(gap)[:300] for gap in handoff.get("gaps", [])[:10]],
        error=str(result.get("error", ""))[:500],
        allowed_review_actions=(["accepted", "revision_requested", "blocked"] if successful else ["blocked"])
            if terminal and pending else [],
        deliverables=[{"index": index, "title": str(item.get("title", ""))[:200],
            "kind": item.get("kind"), "total_chars": len(item.get("content", "")),
            "read_tool": "read_subagent_output"} for index, item in enumerate(handoff.get("deliverables", [])[:30])],
        reference_data=True)
    if result.get("crosspaper_review") and review.get("status") != "blocked":
        output["crosspaper_review"] = result["crosspaper_review"]
    return output
