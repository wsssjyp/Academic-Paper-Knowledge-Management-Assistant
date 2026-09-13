"""LLM-backed standalone query rewriting with safe fallback."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from openai import OpenAI

from app.config import settings
from app.prompts.recommendation import (
    QUERY_REWRITE_SYSTEM,
    QUERY_REWRITE_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

QUERY_REWRITE_MODEL = settings.chat_model


def _build_openai_client() -> OpenAI:
    return OpenAI(
        api_key=settings.resolved_chat_api_key,
        base_url=settings.chat_base_url,
    )


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _build_prompt(
    query: str,
    memory: Mapping[str, Any] | None,
) -> str:
    memory_data = dict(memory or {})
    last_sources = memory_data.get("last_sources") or []
    source_titles = [
        str(_jsonable(source).get("title") or "")
        for source in last_sources
        if isinstance(_jsonable(source), Mapping)
    ]
    return QUERY_REWRITE_USER_TEMPLATE.format(
        query=query,
        recent_messages=json.dumps(
            _jsonable(memory_data.get("recent_messages") or []),
            ensure_ascii=False,
            sort_keys=True,
        ),
        summary=memory_data.get("summary") or "",
        global_profile=json.dumps(
            _jsonable(memory_data.get("global_profile") or {}),
            ensure_ascii=False,
            sort_keys=True,
        ),
        thread_profile=json.dumps(
            _jsonable(memory_data.get("thread_profile") or {}),
            ensure_ascii=False,
            sort_keys=True,
        ),
        last_sources=json.dumps(source_titles, ensure_ascii=False),
    )


def _call_openai(
    client: OpenAI,
    query: str,
    memory: Mapping[str, Any] | None,
) -> str:
    response = client.chat.completions.create(
        model=QUERY_REWRITE_MODEL,
        messages=[
            {"role": "system", "content": QUERY_REWRITE_SYSTEM},
            {"role": "user", "content": _build_prompt(query, memory)},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("empty query rewrite response")
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("query rewrite response must be a JSON object")
    rewritten = parsed.get("query")
    if not isinstance(rewritten, str) or not rewritten.strip():
        raise ValueError("query rewrite response has no query")
    return rewritten.strip()


def rewrite_query(
    query: str,
    memory: Mapping[str, Any] | None = None,
    client: OpenAI | None = None,
) -> str:
    """Return a standalone retrieval query, falling back to the original."""
    if not query.strip():
        return query
    try:
        active_client = client or _build_openai_client()
        return _call_openai(active_client, query, memory)
    except Exception as exc:
        logger.warning("Query rewrite failed, using original query: %s", exc)
        return query


# Compatibility name for callers that prefer an explicit verb.
generate_rewritten_query = rewrite_query
