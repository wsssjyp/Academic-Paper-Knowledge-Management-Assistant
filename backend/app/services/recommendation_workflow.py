"""End-to-end recommendation turn orchestration."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from openai import OpenAI

from app.models.conversation import (
    MessageCreateRequest,
    MessageRecord,
    RecommendationTurnResponse,
)
from app.models.recommendation import RecommendationReport, RecommendationSource
from app.services.conversation_store import (
    ConversationStore,
    conversation_store,
)
from app.services.memory_service import (
    extract_profile_suggestions,
    load_memory,
    maybe_update_summary,
    memory_to_json,
    update_thread_profile,
)
from app.services.query_rewriter import rewrite_query
from app.services.recommendation_agent import generate_recommendations
from app.services.recommendation_context import retrieve_sources

logger = logging.getLogger(__name__)

NO_SOURCES_ERROR = (
    "No relevant papers found. Try a different question or upload more papers."
)
GENERATION_ERROR = "Recommendation generation failed."
RETRIEVAL_ERROR = "Recommendation retrieval failed."


class ThreadNotFoundError(ValueError):
    """Raised when a requested recommendation thread does not exist."""


class MessageNotFoundError(ValueError):
    """Raised when a retry target is missing or does not belong to the thread."""


def _store_or_default(store: ConversationStore | None) -> ConversationStore:
    return store or conversation_store


def _derive_title(content: str, max_length: int = 40) -> str:
    title = " ".join(content.split()).strip()
    if not title:
        return "新会话"
    if len(title) <= max_length:
        return title
    return title[: max_length - 1].rstrip() + "…"


def _turn_response(
    store: ConversationStore,
    thread_id: str,
    user_message: MessageRecord,
    assistant_message: MessageRecord | None,
    sources: list[RecommendationSource],
    report: RecommendationReport | None,
    memory: dict[str, Any],
    error: str | None,
) -> RecommendationTurnResponse:
    thread = store.get_thread(thread_id)
    if thread is None:
        raise ThreadNotFoundError(f"thread not found: {thread_id}")
    refreshed_user = store.get_message(user_message.id) or user_message
    return RecommendationTurnResponse(
        thread=thread,
        user_message=refreshed_user,
        assistant_message=assistant_message,
        sources=sources,
        report=report,
        memory=memory,
        error=error,
    )


def _fail_turn(
    store: ConversationStore,
    thread_id: str,
    user_message: MessageRecord,
    memory: dict[str, Any],
    error: str,
    sources: list[RecommendationSource] | None = None,
) -> RecommendationTurnResponse:
    failed = store.update_message(
        user_message.id,
        status="failed",
        error=error,
    )
    if failed is None:
        raise MessageNotFoundError(f"message not found: {user_message.id}")
    return _turn_response(
        store,
        thread_id,
        failed,
        None,
        sources or [],
        None,
        memory_to_json(memory),
        error,
    )


def _resolve_user_message(
    store: ConversationStore,
    thread_id: str,
    request: MessageCreateRequest,
) -> MessageRecord:
    if request.retry_message_id is None:
        return store.create_message(
            thread_id,
            role="user",
            content=request.content or "",
            status="pending",
        )

    message = store.get_message(request.retry_message_id)
    if message is None or message.thread_id != thread_id or message.role != "user":
        raise MessageNotFoundError(
            f"user message not found: {request.retry_message_id}"
        )
    return message


def _existing_turn(
    store: ConversationStore,
    thread_id: str,
    user_message: MessageRecord,
) -> RecommendationTurnResponse | None:
    assistant = store.get_assistant_reply(user_message.id)
    if assistant is None:
        return None
    return _turn_response(
        store,
        thread_id,
        user_message,
        assistant,
        list(assistant.sources),
        assistant.report,
        assistant.memory,
        None,
    )


async def run_turn(
    thread_id: str,
    request: MessageCreateRequest,
    *,
    store: ConversationStore | None = None,
    rewrite_client: OpenAI | None = None,
    generation_client: OpenAI | None = None,
    summary_client: OpenAI | None = None,
) -> RecommendationTurnResponse:
    """Run or retry one recommendation turn without creating duplicates."""
    active_store = _store_or_default(store)
    thread = active_store.get_thread(thread_id)
    if thread is None:
        raise ThreadNotFoundError(f"thread not found: {thread_id}")

    user_message = _resolve_user_message(active_store, thread_id, request)
    existing = _existing_turn(active_store, thread_id, user_message)
    if existing is not None:
        return existing

    pending_user = active_store.update_message(
        user_message.id,
        status="pending",
        error=None,
    )
    if pending_user is None:
        raise MessageNotFoundError(f"message not found: {user_message.id}")
    user_message = pending_user

    try:
        memory = load_memory(
            thread_id,
            exclude_message_id=user_message.id,
            store=active_store,
        )
    except Exception as exc:
        logger.exception("Failed to load memory for thread %s", thread_id)
        memory = {}
        return _fail_turn(
            active_store,
            thread_id,
            user_message,
            memory,
            f"Memory loading failed: {exc}",
        )

    rewritten_query = rewrite_query(
        user_message.content,
        memory=memory,
        client=rewrite_client,
    )
    try:
        sources = await retrieve_sources(rewritten_query, request.top_k)
    except Exception as exc:
        logger.exception("Recommendation retrieval failed for thread %s", thread_id)
        return _fail_turn(
            active_store,
            thread_id,
            user_message,
            memory,
            f"{RETRIEVAL_ERROR} {exc}".strip(),
        )

    if not sources:
        return _fail_turn(
            active_store,
            thread_id,
            user_message,
            memory,
            NO_SOURCES_ERROR,
        )

    try:
        report = generate_recommendations(
            user_message.content,
            sources,
            client=generation_client,
            rewritten_query=rewritten_query,
            history=memory.get("recent_messages"),
            memory=memory,
        )
    except Exception as exc:
        logger.exception(
            "Recommendation generation failed for thread %s",
            thread_id,
        )
        return _fail_turn(
            active_store,
            thread_id,
            user_message,
            memory,
            f"{GENERATION_ERROR} {exc}".strip(),
            sources=sources,
        )

    first_turn = active_store.count_completed_user_messages(thread_id) == 0
    serialized_memory = memory_to_json(memory)
    try:
        assistant_message = active_store.create_message(
            thread_id,
            role="assistant",
            content=report.summary,
            status="completed",
            report=report,
            sources=sources,
            memory=serialized_memory,
            rewritten_query=rewritten_query,
            reply_to_message_id=user_message.id,
        )
    except sqlite3.IntegrityError:
        concurrent_assistant = active_store.get_assistant_reply(user_message.id)
        if concurrent_assistant is None:
            raise
        completed_user = active_store.update_message(
            user_message.id,
            status="completed",
            error=None,
        )
        if completed_user is None:
            raise MessageNotFoundError(f"message not found: {user_message.id}")
        return _turn_response(
            active_store,
            thread_id,
            completed_user,
            concurrent_assistant,
            list(concurrent_assistant.sources),
            concurrent_assistant.report,
            concurrent_assistant.memory,
            None,
        )
    completed_user = active_store.update_message(
        user_message.id,
        status="completed",
        error=None,
    )
    if completed_user is None:
        raise MessageNotFoundError(f"message not found: {user_message.id}")

    if first_turn and thread.title == "新会话":
        active_store.update_thread(thread_id, title=_derive_title(user_message.content))

    try:
        update_thread_profile(
            thread_id,
            report,
            sources,
            store=active_store,
        )
    except Exception:
        logger.exception("Thread profile update failed for thread %s", thread_id)

    try:
        maybe_update_summary(
            thread_id,
            client=summary_client,
            store=active_store,
        )
    except Exception:
        logger.exception("Summary update failed for thread %s", thread_id)

    try:
        extract_profile_suggestions(
            thread_id,
            completed_user,
            report,
            sources,
            store=active_store,
        )
    except Exception:
        logger.exception("Profile suggestion extraction failed for thread %s", thread_id)

    return _turn_response(
        active_store,
        thread_id,
        completed_user,
        assistant_message,
        sources,
        report,
        serialized_memory,
        None,
    )
