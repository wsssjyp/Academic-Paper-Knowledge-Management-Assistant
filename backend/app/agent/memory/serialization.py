"""Safe history DTOs; checkpoint internals are never returned verbatim."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime
from hashlib import sha256
import json
import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage

_SENSITIVE = re.compile(r"secret|password|authorization|api.?key|access.?token|credential|cookie|runtime.context", re.I)
_METADATA = {"run_id", "parent_id", "parent_message_id", "subagent_id", "namespace", "attachment_ids", "attachments", "version_refs", "candidate_versions", "artifacts", "result_ref", "artifact_refs", "created_at"}


def safe_value(value: Any, *, depth: int = 0) -> Any:
    """Convert known JSON values, filtering sensitive keys recursively."""
    if depth > 12:
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, dict):
        return {str(k): safe_value(v, depth=depth + 1) for k, v in value.items() if not _SENSITIVE.search(str(k)) and not str(k).startswith("__")}
    if isinstance(value, (tuple, list)):
        return [safe_value(v, depth=depth + 1) for v in value]
    # Unknown backend/model/exception objects may include credentials in repr().
    return None


def serialize_messages(messages: list[BaseMessage], *, thread_id: str, created_at: str | None = None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, message in enumerate(messages):
        if isinstance(message, SystemMessage) or message.id == "runtime-context":
            continue
        if (isinstance(message, AIMessage) and message.additional_kwargs.get("answer_pending_validation")
                and not isinstance(message.additional_kwargs.get("answer"), dict)):
            continue
        role = {"human": "user", "ai": "assistant", "tool": "tool"}.get(message.type)
        if role is None:
            continue
        identifier = message.id or sha256(f"{thread_id}:{index}:{message.type}:{json.dumps(message.content, ensure_ascii=False)}".encode()).hexdigest()
        if identifier in seen:
            continue
        seen.add(identifier)
        metadata = {key: safe_value(value) for key, value in message.additional_kwargs.items() if key in _METADATA}
        item = {
            "id": identifier, "thread_id": thread_id, "role": role,
            "content": safe_value(message.content), "metadata": metadata,
            "created_at": metadata.get("created_at") or created_at,
        }
        answer = message.additional_kwargs.get("answer")
        if isinstance(message, AIMessage) and isinstance(answer, dict):
            from app.schemas import FinalAnswer
            try:
                normalized = FinalAnswer.model_validate(answer).model_dump(mode="json")
                item["answer"] = safe_value(normalized)
                item["content"] = normalized["summary"]
            except ValueError:
                pass
        if isinstance(message, AIMessage) and message.tool_calls:
            item["tool_calls"] = safe_value(message.tool_calls)
        if isinstance(message, ToolMessage):
            item.update(tool_call_id=message.tool_call_id, name=message.name, status=message.status)
            if isinstance(message.artifact, dict):
                item["artifact"] = safe_value({k: v for k, v in message.artifact.items() if k in _METADATA})
        result.append(item)
    return result


def serialize_interrupt(interrupt: Any) -> dict[str, Any]:
    return {"id": str(getattr(interrupt, "id", "")), "value": safe_value(getattr(interrupt, "value", None))}


def serialize_task(task: Any, *, namespace: str = "") -> dict[str, Any]:
    return {
        "id": str(task.id), "name": task.name, "namespace": namespace,
        "error": type(task.error).__name__ if task.error and not isinstance(task.error, str) else ("Task failed" if task.error else None),
        "interrupts": [serialize_interrupt(i) for i in task.interrupts],
        "status": "interrupted" if task.interrupts else "failed" if task.error else "completed" if task.result is not None else "pending",
    }
