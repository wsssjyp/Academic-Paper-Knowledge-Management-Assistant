"""Agent middleware compiled into LangGraph nodes."""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.config import settings
from app.v2.agent.llm import UnavailableChatModel, build_chat_model
from app.v2.agent.memory import MemoryService
from app.v2.agent.state import AgentState

logger = logging.getLogger(__name__)


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item if isinstance(item, str) else str(item.get("text", ""))
            for item in content
            if isinstance(item, (str, dict))
        )
    return str(content)


def _fallback_summary(messages: list[Any]) -> str:
    return "\n".join(
        f"{'User' if isinstance(message, HumanMessage) else 'Assistant'}: "
        f"{_message_text(message)}"
        for message in messages
    )[:8000]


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
        previous = state.get("memory", {}).get("summary", {})
        previous_summary = (
            str(previous.get("summary", ""))
            if isinstance(previous, dict)
            else ""
        )
        summary = await self._summarize(previous_summary, recent)
        thread = state.get("thread_data", {})
        await self.service.save_summary(
            user_id=str(thread.get("user_id", "default_user")),
            thread_id=str(thread.get("thread_id", "")),
            summary=summary,
            source_refs=[
                str(getattr(message, "id", ""))
                for message in recent
                if getattr(message, "id", None)
            ],
        )
        return {
            "memory": {
                **state.get("memory", {}),
                "summary": {
                    "summary": summary,
                    "source_refs": [
                        str(getattr(message, "id", ""))
                        for message in recent
                        if getattr(message, "id", None)
                    ],
                },
            }
        }

    @staticmethod
    async def _summarize(previous_summary: str, recent: list[Any]) -> str:
        fallback = _fallback_summary(recent)
        model = build_chat_model()
        if isinstance(model, UnavailableChatModel):
            return fallback
        try:
            response = await model.ainvoke(
                [
                    SystemMessage(
                        content=(
                            "你是研究助手记忆摘要器。把对话压缩为可后续复用的"
                            "研究背景、用户约束、已确认结论和未解决问题。只输出摘要正文。"
                        )
                    ),
                    HumanMessage(
                        content=json.dumps(
                            {
                                "previous_summary": previous_summary,
                                "recent_messages": [
                                    {
                                        "role": (
                                            "user"
                                            if isinstance(message, HumanMessage)
                                            else "assistant"
                                        ),
                                        "content": _message_text(message),
                                    }
                                    for message in recent
                                ],
                            },
                            ensure_ascii=False,
                        )
                    ),
                ]
            )
            summary = _message_text(response).strip()
            return summary[:8000] or fallback
        except Exception:
            logger.exception("memory summarization failed; using fallback")
            return fallback


class ProfileSuggestionMiddleware:
    name = "profile_suggestions"

    def __init__(self, service: MemoryService) -> None:
        self.service = service

    async def before_agent(self, state: AgentState) -> dict[str, Any]:
        return {}

    async def after_agent(self, state: AgentState) -> dict[str, Any]:
        final_answer = state.get("final_answer") or {}
        summary = str(final_answer.get("summary") or "").strip()
        if not summary:
            return {}
        model = build_chat_model()
        if isinstance(model, UnavailableChatModel):
            return {}
        thread = state.get("thread_data", {})
        try:
            response = await model.ainvoke(
                [
                    SystemMessage(
                        content=(
                            "从这轮研究任务中提取可能长期有用的研究画像字段。"
                            "只输出 JSON 数组，每项包含 field、value、reason。"
                            "没有明确依据时返回空数组。"
                        )
                    ),
                    HumanMessage(content=summary),
                ]
            )
            raw = _message_text(response).strip()
            raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```")
            suggestions = json.loads(raw.strip())
        except Exception:
            logger.debug("profile suggestion extraction skipped", exc_info=True)
            return {}
        if not isinstance(suggestions, list):
            return {}
        await self.service.save_suggestions(
            user_id=str(thread.get("user_id", "default_user")),
            thread_id=str(thread.get("thread_id", "")),
            suggestions=suggestions,
        )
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

