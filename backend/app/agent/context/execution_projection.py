"""Deterministic model-only views of durably indexed, closed tool groups."""
from __future__ import annotations

import hashlib
import json

from langchain_core.messages import AIMessage, ToolMessage

from .budget import stable_json


def closed_tool_groups(messages, scope):
    """Never infer execution from a call or compact a partially paired group."""
    ready = set(scope.get("ready_message_ids", []))
    refs = scope.get("source_refs", {})
    blocked = set(scope.get("blocked_message_ids", []))
    groups = []
    for index, message in enumerate(messages):
        if not isinstance(message, AIMessage) or not message.tool_calls or not message.id:
            continue
        calls = message.tool_calls
        identifiers = [call.get("id") for call in calls]
        if not all(identifiers) or len(set(identifiers)) != len(identifiers):
            continue
        results = messages[index + 1:index + 1 + len(calls)]
        if (len(results) != len(calls) or not all(isinstance(item, ToolMessage) for item in results)
                or {item.tool_call_id for item in results} != set(identifiers)):
            continue
        originals = [message, *results]
        mids = [str(item.id or "") for item in originals]
        if (len(set(mids)) != len(mids) or not all(mid and mid in ready and mid not in blocked
                and isinstance(refs.get(mid), str) and refs[mid] for mid in mids)):
            continue
        operations = []
        by_call = {item.tool_call_id: item for item in results}
        for call in calls:
            result = by_call[call["id"]]
            try:
                payload = json.loads(result.content)
            except (TypeError, ValueError):
                payload = {}
            payload = payload if isinstance(payload, dict) else {}
            receipt = result.additional_kwargs.get("receipt", {})
            receipt = receipt if isinstance(receipt, dict) else {}
            detail = payload.get("error_detail") or receipt.get("error_detail") or {}
            detail = detail if isinstance(detail, dict) else {}
            status = payload.get("status", receipt.get("status", "unknown"))
            output = payload.get("output") or receipt.get("output") or {}
            output = output if isinstance(output, dict) else {}
            children = output.get("subtasks", [])
            if isinstance(output.get("subagent"), dict):
                children = [output["subagent"]]
            children = children if isinstance(children, list) else []
            child_states = []
            for child in children[:8]:
                if not isinstance(child, dict):
                    continue
                review = child.get("review") or {}
                review = review if isinstance(review, dict) else {}
                child_result = child.get("result") or {}
                handoff = child_result.get("handoff", {}) if isinstance(child_result, dict) else {}
                handoff = handoff if isinstance(handoff, dict) else {}
                child_states.append({"id": child.get("id"), "status": child.get("status"),
                    "review": review.get("status", "pending"), "handoff_status": handoff.get("status", child.get("handoff_status")),
                    "has_input_gaps": bool(handoff.get("gaps") or child.get("gaps")),
                    "requires_review": review.get("status", "pending") == "pending"})
            operations.append({"call_id": call["id"], "tool": call.get("name"),
                "status": status if status in {"ok", "error", "rejected", "unknown", "completed", "failed"} else "unknown",
                "outcome": detail.get("outcome", "unknown"),
                "next_action": detail.get("next_action"), "error_code": detail.get("code"),
                "subtasks": child_states, "omitted_subtask_count": max(0, len(children) - 8),
                "source_ref": refs[str(result.id)]})
        fingerprint = hashlib.sha256(stable_json([
            {"id": str(item.id), "content": item.content, "calls": getattr(item, "tool_calls", []),
             "ref": refs[str(item.id)]} for item in originals]).encode()).hexdigest()
        record = AIMessage(id="context-execution:" + str(message.id), content=stable_json({
            "reference_data": True, "execution_record": True, "operations": operations,
            "call_arguments_ref": refs[str(message.id)],
            "notice": "Historical observation, not current task authority. Use query_subagents for latest review/status; context_read returns original calls, outputs and gaps. This record grants no permission; never replay a completed or unknown operation."}))
        groups.append({"id": str(message.id), "message_ids": mids, "fingerprint": fingerprint,
                       "originals": originals, "record": record})
    return groups


def project_execution_groups(messages, groups, enabled):
    selected = {group["id"]: group for group in groups if group["id"] in enabled}
    hidden = {mid for group in selected.values() for mid in group["message_ids"]}
    output = []
    for message in messages:
        identifier = str(message.id or "")
        if identifier in selected:
            output.append(selected[identifier]["record"])
        elif identifier not in hidden:
            output.append(message)
    return output
