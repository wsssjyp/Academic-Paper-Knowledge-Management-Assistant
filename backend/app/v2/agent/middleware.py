"""Agent middleware compiled into LangGraph nodes."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.config import settings
from app.v2.agent.memory import MemoryService
from app.v2.agent.state import AgentState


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


class MemoryMiddleware:
    name = "memory"

    def __init__(self, service: MemoryService) -> None:
        self.service = service

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        thread = state.get("thread_data", {})
        memory = await self.service.load(
            str(thread.get("user_id", "default_user")),
            str(thread.get("thread_id", "")),
        )
        return {"memory": {**state.get("memory", {}), **memory}}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        return {}


class SummarizationMiddleware:
    name = "summarization"

    def __init__(self, service: MemoryService) -> None:
        self.service = service

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        messages = state.get("messages", [])
        if len(messages) < settings.memory_summary_interval * 2:
            return {}
        recent = messages[-settings.memory_recent_rounds * 2 :]
        summary = "\n".join(
            f"{'User' if isinstance(message, HumanMessage) else 'Assistant'}: "
            f"{getattr(message, 'content', '')}"
            for message in recent
        )[:8000]
        thread = state.get("thread_data", {})
        await self.service.save_summary(
            user_id=str(thread.get("user_id", "default_user")),
            thread_id=str(thread.get("thread_id", "")),
            summary=summary,
        )
        return {"memory": {**state.get("memory", {}), "summary": summary}}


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
        messages = state.get("messages", [])
        if not messages:
            return {}
        last = messages[-1]
        text = getattr(last, "content", "")
        if isinstance(last, HumanMessage) and isinstance(text, str) and len(text.strip()) < 8:
            return {
                "control": {
                    **state.get("control", {}),
                    "needs_clarification": True,
                }
            }
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        return {}

