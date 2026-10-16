"""Read-only DeepAgents checkpoint facade with custom-runtime compatibility.

The reader never has the executable runtime, network model or business tools.
DeepAgents supplies the message/schema view; an inert graph reconstructed from
native channel evidence supplies custom node/task identities. Neither is run.
"""
from __future__ import annotations

import base64
from copy import deepcopy
from hashlib import sha256
import json
from typing import Any, TypedDict, get_type_hints
from uuid import NAMESPACE_URL, uuid5

from deepagents import GeneralPurposeSubagentProfile, HarnessProfile, create_deep_agent, register_harness_profile
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START
from langgraph.graph.message import add_messages

from app.agent.state import AgentState
from app.agent.state.compiler import compile_history_graph
from app.agent.memory.serialization import safe_value, serialize_interrupt, serialize_messages, serialize_task


class _UnreadableModel(BaseChatModel):
    model_name: str = "paper-history:read-only"

    @property
    def _llm_type(self) -> str:
        return "paper-history"

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("history reader cannot execute a model")

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("history reader cannot execute a model")

    def bind_tools(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("history reader cannot bind executable tools")


class _PinnedSaver(BaseCheckpointSaver):
    """Immutable request snapshot; all inherited mutations raise NotImplementedError."""
    def __init__(self, source: BaseCheckpointSaver, saved: Any):
        super().__init__(serde=source.serde)
        self._saved = deepcopy(saved)

    async def aget_tuple(self, config: Any) -> Any:
        return deepcopy(self._saved)


async def _never_run(state: Any) -> Any:
    raise RuntimeError("history compatibility nodes cannot execute")


def _schema(saved: Any) -> Any:
    fields = get_type_hints(AgentState, include_extras=True)
    for key in saved.checkpoint.get("channel_values", {}):
        if not key.startswith("__") and not key.startswith("branch:"):
            fields.setdefault(key, Any)
    return TypedDict("HistoryCompatibleState", fields, total=False)


class HistoryReader:
    """Only ``read``, ``page`` and ``state`` are public operations.

    Authentication and thread ownership are required at the API boundary. This
    class deliberately contains no service initialization or graph mutations.
    """
    def __init__(self, checkpointer: BaseCheckpointSaver, store: Any = None):
        self._checkpointer = checkpointer
        self._store = store
        register_harness_profile("paper-history:read-only", HarnessProfile(
            general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
            excluded_middleware=frozenset({"SummarizationMiddleware"}),
            excluded_tools=frozenset({"read_file"}),
        ))

    async def _snapshot(self, saved: Any) -> Any:
        pinned = _PinnedSaver(self._checkpointer, saved)
        schema = _schema(saved)
        config = deepcopy(saved.config)
        # The saver is pinned already. Omitting the ID enables LangGraph's
        # native pending-write projection exactly once, with normal reducers.
        config["configurable"].pop("checkpoint_id", None)
        config["configurable"]["__pregel_checkpointer"] = pinned
        deep_graph = create_deep_agent(
            model=_UnreadableModel(), tools=[], subagents=[], skills=None, memory=None,
            # 0.7.23 requires read_file scaffolding. The harness explicitly
            # hides it; no write/execute/task tools or network backend exist.
            middleware=[FilesystemMiddleware(tools=["read_file"])], state_schema=schema,
            checkpointer=pinned, store=None, name="paper-history-reader",
        )
        deep_snapshot = await deep_graph.aget_state(config)
        checkpoint = saved.checkpoint
        names = {key.removeprefix("branch:to:") for key in checkpoint.get("channel_versions", {}) if key.startswith("branch:to:")}
        names.update(name for name in checkpoint.get("versions_seen", {}) if not name.startswith("__"))
        for send in checkpoint.get("channel_values", {}).get("__pregel_tasks", []):
            if getattr(send, "node", None):
                names.add(send.node)
        names.discard(START)
        names.discard(END)
        if not names:
            return deep_snapshot
        compatibility = compile_history_graph(schema=schema, names=sorted(names),
            handler=_never_run, checkpointer=pinned)
        snapshot = await compatibility.aget_state(config)
        # Custom graph names differ from DeepAgents' model/tool nodes. The
        # reconstructed graph also projects writes from those custom tasks.
        return snapshot

    async def _read_snapshot(self, thread_id: str, *, graph_version: str | None = None, checkpoint_id: str | None = None) -> Any:
        config: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        if graph_version:
            config["configurable"]["graph_version"] = graph_version
        if checkpoint_id:
            config["configurable"]["checkpoint_id"] = checkpoint_id
        saved = await self._checkpointer.aget_tuple(config)
        if saved is None:
            if checkpoint_id:
                raise ValueError("history checkpoint no longer exists")
            return None
        actual_version = saved.metadata.get("graph_version") or saved.config.get("configurable", {}).get("graph_version")
        if graph_version and actual_version and graph_version != actual_version:
            raise ValueError("history graph version does not match")
        return await self._snapshot(saved)

    async def page(self, thread_id: str, *, graph_version: str | None = None, cursor: str | None = None, limit: int = 50, latest: bool = False) -> dict[str, Any]:
        if not 1 <= limit <= 200:
            raise ValueError("history page limit must be between 1 and 200")
        offset, checkpoint_id, expected_digest = 0, None, None
        if cursor:
            try:
                if len(cursor) > 4096:
                    raise ValueError()
                data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
                if data["thread_id"] != thread_id or data.get("graph_version") != graph_version:
                    raise ValueError()
                offset = data["offset"]
                checkpoint_id = data["checkpoint_id"]
                expected_digest = data["digest"]
                latest = bool(data.get("latest", False))
                if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 or not isinstance(checkpoint_id, str):
                    raise ValueError()
            except Exception as exc:
                raise ValueError("invalid history cursor") from exc
        snapshot = await self._read_snapshot(thread_id, graph_version=graph_version, checkpoint_id=checkpoint_id)
        if snapshot is None:
            return {"messages": [], "checkpoint_id": None, "next_cursor": None}
        checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        messages = serialize_messages(snapshot.values.get("messages", []), thread_id=thread_id, created_at=snapshot.created_at)
        digest = sha256(json.dumps(messages, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if expected_digest and expected_digest != digest:
            raise ValueError("checkpoint pending writes changed; reload history")
        if offset > len(messages):
            raise ValueError("invalid history cursor offset")
        next_cursor = None
        if latest:
            if not cursor:
                offset = len(messages)
            start = max(0, offset - limit)
            page = messages[start:offset]
            if start > 0:
                data = {"thread_id": thread_id, "graph_version": graph_version, "checkpoint_id": checkpoint_id,
                    "offset": start, "digest": digest, "latest": True}
                next_cursor = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
        else:
            page = messages[offset:offset + limit]
        if not latest and offset + limit < len(messages):
            data = {"thread_id": thread_id, "graph_version": graph_version, "checkpoint_id": checkpoint_id, "offset": offset + limit, "digest": digest}
            next_cursor = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
        return {"messages": page, "checkpoint_id": checkpoint_id, "next_cursor": next_cursor}

    async def state(self, thread_id: str, *, graph_version: str | None = None) -> dict[str, Any]:
        snapshot = await self._read_snapshot(thread_id, graph_version=graph_version)
        if snapshot is None:
            return {"checkpoint_id": None, "next": [], "interrupts": [], "tasks": [], "subagents": [], "control": {}}
        checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        control = snapshot.values.get("control", {})
        subagents: list[dict[str, Any]] = []
        visited: set[str] = set()
        # Only descendants of currently pending parent tasks are eligible; old
        # finished namespaces from previous runs are not mixed into history.
        async def descendants(current: Any, namespace: str, depth: int = 0) -> None:
            if depth >= 8:
                raise ValueError("checkpoint subgraph depth exceeds supported limit")
            for task in current.tasks:
                child_ns = f"{namespace}|{task.name}:{task.id}" if namespace else f"{task.name}:{task.id}"
                if child_ns in visited:
                    continue
                config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": child_ns}}
                child_saved = await self._checkpointer.aget_tuple(config)
                if child_saved is None:
                    continue
                visited.add(child_ns)
                child = await self._snapshot(child_saved)
                item = {
                    "id": task.id, "name": task.name, "namespace": child_ns,
                    "checkpoint_id": child.config["configurable"]["checkpoint_id"],
                    "next": list(child.next), "interrupts": [serialize_interrupt(i) for i in child.interrupts],
                    "tasks": [serialize_task(t, namespace=child_ns) for t in child.tasks],
                    "messages": serialize_messages(child.values.get("messages", []), thread_id=thread_id, created_at=child.created_at),
                }
                subagents.append(item)
                await descendants(child, child_ns, depth + 1)
        await descendants(snapshot, "")
        references = list(snapshot.values.get("subagents", []))
        for call in snapshot.values.get("pending_tool_calls", []):
            if call.get("name") != "delegate_subagent":
                continue
            child_id = str(uuid5(NAMESPACE_URL, f"{control.get('run_id')}:{call.get('id')}:child"))
            references.append({"id": child_id, "checkpoint_ns": f"subagent:{child_id}", "tool_call_id": call.get("id")})
        for ref in references:
            if not isinstance(ref, dict):
                continue
            child_ns = ref.get("checkpoint_ns")
            if not isinstance(child_ns, str) or child_ns != f"subagent:{ref.get('id')}" or child_ns in visited:
                continue
            child_saved = await self._checkpointer.aget_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": child_ns}})
            if child_saved is None:
                continue
            visited.add(child_ns)
            child = await self._snapshot(child_saved)
            subagents.append({
                "id": ref.get("id"), "name": "delegate_subagent", "namespace": child_ns,
                "parent_run_id": ref.get("parent_run_id") or control.get("run_id"),
                "tool_call_id": ref.get("tool_call_id"), "status": ref.get("status") or child.values.get("control", {}).get("status"),
                "checkpoint_id": child.config["configurable"]["checkpoint_id"],
                "next": list(child.next), "interrupts": [serialize_interrupt(i) for i in child.interrupts],
                "tasks": [serialize_task(t, namespace=child_ns) for t in child.tasks],
                "messages": serialize_messages(child.values.get("messages", []), thread_id=thread_id, created_at=child.created_at),
            })
            await descendants(child, child_ns)
        return {
            "checkpoint_id": checkpoint_id, "next": list(snapshot.next),
            "interrupts": [serialize_interrupt(i) for i in snapshot.interrupts],
            "tasks": [serialize_task(t) for t in snapshot.tasks], "subagents": subagents,
            "control": {key: safe_value(control[key]) for key in ("run_id", "status") if key in control},
            "memory_sync": safe_value(snapshot.values.get("memory_sync", {})),
            "delivery": safe_value(snapshot.values.get("delivery", {})),
        }

    async def read(self, thread_id: str, *, graph_version: str | None = None) -> dict[str, Any]:
        """Alias for the safe state projection; raw snapshots stay private."""
        return await self.state(thread_id, graph_version=graph_version)
