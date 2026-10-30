"""General agent middleware compiled into LangGraph nodes."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage

from app.config import settings
from app.agent.state import AgentState


class ThreadDataMiddleware:
    name = "thread_data"

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        thread_data = dict(state.get("thread_data", {}))
        if not thread_data.get("user_id"):
            thread_data["user_id"] = "default_user"
        return {"thread_data": thread_data}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        return {}


class UploadsMiddleware:
    name = "uploads"

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        messages = state.get("messages", [])
        if not messages:
            return {}
        text = getattr(messages[-1], "content", "")
        if isinstance(text, str) and "upload" in text.lower():
            todo = list(state.get("todo", []))
            todo.append(
                {
                    "id": "upload-followup",
                    "text": "Check ingestion status before answering.",
                    "status": "pending",
                }
            )
            return {"todo": todo}
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        return {}


class TodoMiddleware:
    name = "todo"

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        final_answer = state.get("final_answer") or {}
        if not final_answer.get("summary"):
            return {}
        todo = [
            {**item, "status": "completed"}
            for item in state.get("todo", [])
        ]
        return {"todo": todo}


class ClarificationMiddleware:
    name = "clarification"

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        if state.get("control", {}).get("intent_router_mode") == "on":
            return {}
        messages = state.get("messages", [])
        if not messages:
            return {}
        last = messages[-1]
        text = getattr(last, "content", "")
        minimum = max(0, settings.agent_clarification_min_chars)
        if (
            minimum > 0
            and isinstance(last, HumanMessage)
            and isinstance(text, str)
            and len(text.strip()) < minimum
        ):
            return {
                "control": {
                    **state.get("control", {}),
                    "needs_clarification": True,
                    "clarification": (
                        "请补充更具体的研究目标、约束条件或希望比较的方法。"
                    ),
                }
            }
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        return {}
