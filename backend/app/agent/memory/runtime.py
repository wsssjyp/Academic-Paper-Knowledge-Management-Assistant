"""Bounded authority-backed memory projections for model calls and checkpoints."""
from __future__ import annotations

import json

from sqlalchemy import select
from app.config import settings
from app.db import session_scope
from app.models.orm import Run


def entry_projection(entries):
    keys = ("id", "revision", "content", "kind", "scope", "project_id", "fact_key", "pinned", "valid_from", "valid_until", "evidence_ids", "method")
    return [{key: row.get(key) for key in keys} for row in entries]


def is_memory_path(path):
    return isinstance(path, str) and (path == "/memories" or path.startswith("/memories/"))


def current_query(state):
    from langchain_core.messages import HumanMessage
    for message in reversed(state.get("messages", [])):
        if isinstance(message, HumanMessage):
            return message.content if isinstance(message.content, str) else json.dumps(message.content, ensure_ascii=False)
    return ""


async def record_selection(state, projection):
    """Audit the actual versions used, without putting private content in events."""
    control = state.get("control", {})
    run_id = control.get("run_id")
    if not run_id or control.get("subtask_id"):
        return
    user_id = state.get("thread_data", {}).get("user_id")
    async with session_scope() as session:
        row = await session.scalar(select(Run).where(Run.id == run_id, Run.user_id == user_id).with_for_update())
        if row is None or row.input_json.get("project_id") != control.get("project_id"):
            raise PermissionError("Memory recall Run ownership mismatch")
        audit = {key: projection.get(key) for key in ("references", "status", "degraded", "constraints_overflow",
            "selection_chars", "context_chars", "latency_ms", "watermark", "coverage_incomplete", "mode", "degraded_reason", "experiment_group", "experiment_enabled")}
        previous = dict(row.state_json or {})
        calls = list(previous.get("memory_calls", []))
        calls.append(audit)
        row.state_json = {**previous, "memory_selection": audit, "memory_calls": calls[-100:]}


async def load_runtime_memory(state):
    from app.agent.memory.structured import structured_memory
    from app.agent.memory.recall import recall_memory
    from app.agent.memory.pipeline import pending_user_inputs
    from app.agent.memory.updates import notes_service
    user_id = state.get("thread_data", {}).get("user_id")
    project_id = state.get("control", {}).get("project_id")
    if not user_id or not project_id or state.get("control", {}).get("subtask_id"):
        return None
    rollout = await structured_memory.mode_view(user_id, project_id)
    mode = rollout["mode"]
    if mode == "off":
        return None
    budget = settings.agent_context_char_budget // 4
    pending = await pending_user_inputs(user_id, project_id, char_budget=budget // 3)
    raw_cost = sum(len(row["content"]) + 100 for row in pending["items"])
    selection = await recall_memory(user_id, project_id, current_query(state), char_budget=max(0, budget - raw_cost))
    projection = {**selection, **pending, "mode": mode,
        "experiment_group": rollout.get("experiment_group"), "experiment_enabled": False}
    memory = dict(state.get("memory", {}))
    if mode == "on":
        # Raw legacy notes/profiles and summaries may contain superseded facts.
        # Checkpoint messages stay intact, but these projections are not reused.
        memory = {key: value for key, value in memory.items() if key not in
            {"global_profile", "thread_profile", "summary", "work_notes", "memory26"}}
        notes = await notes_service._snapshot(user_id, project_id)
        notes["content"] = ""
        notes["sync_status"] = "pending" if pending["items"] else "synced"
        notes["update_jobs"] = []
    else:
        # Shadow observes the new selection without changing the old model input.
        notes = await notes_service.get(user_id, project_id)
    async with session_scope() as session:
        notes["current_workspace_facts"] = await notes_service._facts_patch(session, user_id, project_id)
    run_id = state.get("control", {}).get("run_id")
    if run_id:
        notes["draft_memory"] = await notes_service.draft_reference_for_run(user_id, project_id, run_id)
    memory.update(work_notes=notes, memory26=projection)
    return {"memory": memory, "memory_sync": {"status": notes["sync_status"],
        "mode": mode, "degraded": selection.get("degraded", False),
        "coverage_incomplete": pending["coverage_incomplete"], "watermark": pending["watermark"]}}


async def refresh_model_memory(state):
    """Run before *each* model call, including a restored checkpoint."""
    from app.agent.memory.recall import revalidate_memory, select_entries
    from langchain_core.messages import ToolMessage
    memory = dict(state.get("memory", {}))
    projection = memory.get("memory26")
    if not projection:
        return state
    control = state.get("control", {})
    user_id = state.get("thread_data", {}).get("user_id")
    project_id = control.get("project_id")
    references = list(projection.get("references", []))
    if projection.get("mode") == "on" and not control.get("subtask_id"):
        for message in reversed(state.get("messages", [])):
            if not isinstance(message, ToolMessage):
                continue
            receipt = message.additional_kwargs.get("receipt", {})
            if receipt.get("status") != "ok":
                continue
            is_memory = message.name in {"memory_read", "memory_search"} or (
                message.name == "file_read" and is_memory_path(receipt.get("arguments", {}).get("path")))
            if is_memory:
                references = [*receipt.get("output", {}).get("references", []), *references]
    references.sort(key=lambda ref: {"pinned": 0, "exact": 1}.get(ref.get("method"), 2))
    entries = entry_projection(await revalidate_memory(user_id, project_id, references))
    selection = select_entries([row for row in entries if row.get("method") == "pinned"],
        [row for row in entries if row.get("method") == "exact"],
        [row for row in entries if row.get("method") not in {"pinned", "exact"}],
        char_budget=settings.agent_context_char_budget // 4)
    entries = selection["entries"]
    projection = {**projection, **selection,
        "constraints_overflow": projection.get("constraints_overflow", False) or selection["constraints_overflow"]}
    if projection.get("mode") == "on" and not control.get("subtask_id"):
        from app.agent.memory.pipeline import pending_user_inputs
        budget = settings.agent_context_char_budget // 4
        remaining = max(0, budget - len(json.dumps(entries, ensure_ascii=False)))
        pending = await pending_user_inputs(user_id, project_id, char_budget=remaining)
        projection.update(pending)
        # Do not reuse summary material assembled before a forget/correction.
        memory.pop("summary", None)
        memory["global_profile"] = {}
        memory["thread_profile"] = {}
        memory["work_notes"] = {**memory.get("work_notes", {}), "content": ""}
    elif control.get("subtask_id"):
        projection["items"] = []
    memory["memory26"] = projection
    projection["context_chars"] = projection.get("selection_chars", 0) + len(json.dumps(projection.get("items", []), ensure_ascii=False))
    memory_tools = {receipt.get("tool_call_id") for receipt in state.get("receipts", [])
        if receipt.get("tool_name") in {"memory_read", "memory_search", "memory_suggest"}
        or receipt.get("tool_name") in {"file_read", "file_search", "file_write"} and is_memory_path(receipt.get("arguments", {}).get("path"))}
    messages = [message.model_copy(update={"content": "[Historical memory projection retired; use the current authority-checked effective_memory.]"})
        if isinstance(message, ToolMessage) and (message.name in {"memory_read", "memory_search", "memory_suggest"}
            or message.name in {"file_read", "file_search", "file_write"} and is_memory_path(message.additional_kwargs.get("receipt", {}).get("arguments", {}).get("path"))
            or message.tool_call_id in memory_tools) and projection.get("mode") == "on" else message for message in state.get("messages", [])]
    result = {**state, "memory": memory, "messages": messages}
    await record_selection(result, projection)
    return result


async def child_memory(user_id, project_id, references):
    """Only explicitly handed-off authority references enter a child's state."""
    from app.agent.memory.recall import revalidate_memory
    entries = entry_projection(await revalidate_memory(user_id, project_id, references))
    valid = {(row["id"], row["revision"]) for row in entries}
    return {"memory26": {"mode": "on", "entries": entries,
        "references": [ref for ref in references if (ref["id"], ref["revision"]) in valid],
        "items": [], "status": "parent_selected", "coverage_incomplete": False}}
