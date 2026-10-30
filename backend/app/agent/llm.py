"""LangChain model construction for the runtime."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import settings


class UnavailableChatModel(BaseChatModel):
    """Deterministic fallback used when no chat credentials are configured."""

    @property
    def _llm_type(self) -> str:
        return "unavailable-chat-model"

    def _generate(
        self,
        messages: list,
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=(
                            "聊天模型未配置。请设置 CHAT_API_KEY 与 CHAT_BASE_URL "
                            "后重新运行。"
                        )
                    )
                )
            ]
        )


def build_chat_model(model_name: str | None = None) -> BaseChatModel:
    """Create the OpenAI-compatible LangChain chat model."""
    if not settings.resolved_chat_api_key:
        return UnavailableChatModel()
    try:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=model_name or settings.chat_model,
            api_key=settings.resolved_chat_api_key,
            base_url=settings.chat_base_url,
            timeout=60,
            max_retries=2,
            temperature=0,
            **({"stream_usage": True} if settings.context_management_enabled else {}),
        )
    except Exception:
        return UnavailableChatModel()


def build_router_model(model_name: str | None = None) -> BaseChatModel:
    """A separate client prevents provider retries from escaping the Run budget."""
    if not settings.resolved_chat_api_key:
        return UnavailableChatModel()
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=model_name or settings.chat_model,
        api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
        timeout=settings.intent_router_timeout_seconds, max_retries=0, temperature=0,
        max_tokens=4096, extra_body={"response_format": {"type": "json_object"}})

