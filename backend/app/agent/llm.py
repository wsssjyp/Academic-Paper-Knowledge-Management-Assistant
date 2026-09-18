"""Small async wrapper around an OpenAI-compatible JSON chat model."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol

from openai import OpenAI
from pydantic import BaseModel, Field

from app.config import settings


class LLMUsage(BaseModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cost: float = Field(default=0.0, ge=0.0)

    def add(self, other: "LLMUsage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.cost += other.cost

    @property
    def tokens(self) -> int:
        return self.total_tokens or (
            self.prompt_tokens + self.completion_tokens
        )


class LLMResult(BaseModel):
    data: dict[str, Any]
    usage: LLMUsage = Field(default_factory=LLMUsage)


class JsonLLM(Protocol):
    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.1,
    ) -> LLMResult:
        ...


class OpenAIJsonLLM:
    """Run synchronous OpenAI-compatible calls without blocking the event loop."""

    def __init__(
        self,
        client: OpenAI | None = None,
        model: str | None = None,
    ) -> None:
        self.client = client or OpenAI(
            api_key=settings.resolved_chat_api_key,
            base_url=settings.chat_base_url,
        )
        self.model = model or settings.chat_model

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.1,
    ) -> LLMResult:
        return await asyncio.to_thread(
            self._call,
            system,
            user,
            temperature,
        )

    def _call(
        self,
        system: str,
        user: str,
        temperature: float,
    ) -> LLMResult:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            temperature=temperature,
        )
        content = response.choices[0].message.content
        if not content:
            raise ValueError("LLM returned an empty JSON response")
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("LLM response must be a JSON object")
        raw_usage = response.usage
        usage = LLMUsage(
            prompt_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(raw_usage, "total_tokens", 0) or 0,
            cost=0.0,
        )
        return LLMResult(data=parsed, usage=usage)
