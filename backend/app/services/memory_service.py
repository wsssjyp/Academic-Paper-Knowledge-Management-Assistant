"""Three-layer recommendation memory, rolling summaries, and profile hints."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from openai import OpenAI

from app.config import settings
from app.models.conversation import MessageRecord
from app.models.profile import ProfileFieldsPatch, ProfileSuggestion
from app.models.recommendation import RecommendationReport, RecommendationSource
from app.prompts.recommendation import (
    SUMMARY_SYSTEM,
    SUMMARY_USER_TEMPLATE,
)
from app.services.conversation_store import (
    ConversationStore,
    conversation_store,
)

logger = logging.getLogger(__name__)

SUMMARY_MODEL = settings.chat_model
MAX_DIRECTIONS = 8
MAX_METHODS = 12
MAX_DATA_CONSTRAINTS = 8

_PROFILE_LABEL_ALIASES = {
    "研究方向": "research_directions",
    "研究领域": "research_directions",
    "方向": "research_directions",
    "resources": "resources",
    "resource": "resources",
    "资源": "resources",
    "可用资源": "resources",
    "计算资源": "resources",
    "数据约束": "data_constraints",
    "数据限制": "data_constraints",
    "数据条件": "data_constraints",
    "方法偏好": "method_preferences",
    "偏好方法": "method_preferences",
    "方法": "method_preferences",
    "固定论文": "fixed_papers",
    "固定文献": "fixed_papers",
    "固定论文列表": "fixed_papers",
}
_LABEL_PATTERN = re.compile(
    r"(?P<label>"
    + "|".join(
        re.escape(label)
        for label in sorted(_PROFILE_LABEL_ALIASES, key=len, reverse=True)
    )
    + r")\s*[:：]",
    re.IGNORECASE,
)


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


def _deduplicate(
    values: Sequence[str],
    limit: int,
) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = value.strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(item)
        if len(output) >= limit:
            break
    return output


def _store_or_default(store: ConversationStore | None) -> ConversationStore:
    return store or conversation_store


def load_memory(
    thread_id: str,
    exclude_message_id: str | None = None,
    store: ConversationStore | None = None,
) -> dict[str, Any]:
    """Load recent messages, rolling summary, profiles, and last sources."""
    active_store = _store_or_default(store)
    thread = active_store.get_thread(thread_id)
    if thread is None:
        raise ValueError(f"thread not found: {thread_id}")

    recent_messages = active_store.list_recent_messages(
        thread_id,
        exclude_message_id=exclude_message_id,
        round_limit=settings.memory_recent_rounds,
    )
    last_sources: list[RecommendationSource] = []
    for message in reversed(recent_messages):
        if message.role == "assistant" and message.sources:
            last_sources = list(message.sources)
            break

    return {
        "recent_messages": recent_messages,
        "summary": thread.summary,
        "global_profile": active_store.get_profile(),
        "thread_profile": thread.thread_profile,
        "last_sources": last_sources,
    }


def memory_to_json(memory: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a memory state into a JSON-serializable dictionary."""
    return {
        "recent_messages": _jsonable(memory.get("recent_messages") or []),
        "summary": str(memory.get("summary") or ""),
        "global_profile": _jsonable(memory.get("global_profile") or {}),
        "thread_profile": _jsonable(memory.get("thread_profile") or {}),
        "last_sources": _jsonable(memory.get("last_sources") or []),
    }


def _source_tags(source: RecommendationSource) -> dict[str, list[str]]:
    retrieval_context = source.retrieval_context or {}
    context = source.context or {}
    paper = context.get("paper") if isinstance(context, Mapping) else None
    values: list[Any] = [
        retrieval_context.get("tags")
        if isinstance(retrieval_context, Mapping)
        else None,
        context.get("tags") if isinstance(context, Mapping) else None,
        paper.get("tags") if isinstance(paper, Mapping) else None,
        paper,
    ]
    output = {
        "directions": [],
        "proposed_methods": [],
        "datasets": [],
    }
    for raw_value in values:
        if not isinstance(raw_value, Mapping):
            continue
        for field in output:
            raw_items = raw_value.get(field)
            if isinstance(raw_items, list):
                output[field].extend(
                    item for item in raw_items if isinstance(item, str)
                )
    return output


def update_thread_profile(
    thread_id: str,
    report: RecommendationReport,
    sources: Sequence[RecommendationSource],
    store: ConversationStore | None = None,
):
    """Deterministically merge report/source signals into the thread profile."""
    active_store = _store_or_default(store)
    thread = active_store.get_thread(thread_id)
    if thread is None:
        raise ValueError(f"thread not found: {thread_id}")

    directions: list[str] = []
    methods: list[str] = []
    datasets: list[str] = []
    for source in sources:
        tags = _source_tags(source)
        directions.extend(tags["directions"])
        methods.extend(tags["proposed_methods"])
        datasets.extend(tags["datasets"])

    for experiment in report.experiments:
        methods.extend(experiment.methods)
        datasets.extend(experiment.datasets)

    profile = thread.thread_profile
    merged = ProfileFieldsPatch(
        research_directions=_deduplicate(
            [*profile.research_directions, *directions],
            MAX_DIRECTIONS,
        ),
        method_preferences=_deduplicate(
            [*profile.method_preferences, *methods],
            MAX_METHODS,
        ),
        data_constraints=_deduplicate(
            [*profile.data_constraints, *datasets],
            MAX_DATA_CONSTRAINTS,
        ),
    )
    return active_store.update_thread(
        thread_id,
        {"thread_profile": merged},
    )


def _summary_messages(messages: Sequence[MessageRecord]) -> list[dict[str, Any]]:
    return [
        {
            "role": message.role,
            "content": message.content,
            "status": message.status,
        }
        for message in messages
    ]


def _call_summary(
    client: OpenAI,
    summary: str,
    messages: Sequence[MessageRecord],
) -> str:
    response = client.chat.completions.create(
        model=SUMMARY_MODEL,
        messages=[
            {"role": "system", "content": SUMMARY_SYSTEM},
            {
                "role": "user",
                "content": SUMMARY_USER_TEMPLATE.format(
                    summary=summary,
                    messages=json.dumps(
                        _summary_messages(messages),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                ),
            },
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    content = response.choices[0].message.content
    if not content:
        raise ValueError("empty summary response")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        parsed = {"summary": content.strip()}
    if not isinstance(parsed, dict):
        raise ValueError("summary response must be a JSON object")
    summary_text = parsed.get("summary")
    if not isinstance(summary_text, str) or not summary_text.strip():
        raise ValueError("summary response has no summary")
    return summary_text.strip()


def maybe_update_summary(
    thread_id: str,
    client: OpenAI | None = None,
    store: ConversationStore | None = None,
) -> bool:
    """Update the rolling summary every configured number of completed turns."""
    active_store = _store_or_default(store)
    thread = active_store.get_thread(thread_id)
    if thread is None:
        raise ValueError(f"thread not found: {thread_id}")

    completed_count = active_store.count_completed_user_messages(thread_id)
    interval = max(1, settings.memory_summary_interval)
    if completed_count == 0 or completed_count % interval != 0:
        return False

    try:
        messages = active_store.list_recent_messages(
            thread_id,
            round_limit=max(interval, 2),
        )
        active_client = client or _build_openai_client()
        summary = _call_summary(active_client, thread.summary, messages)
        active_store.update_thread(
            thread_id,
            {
                "summary": summary,
                "summary_updated_at": datetime.now(timezone.utc),
            },
        )
        return True
    except Exception as exc:
        logger.warning(
            "Rolling summary update failed for thread %s: %s",
            thread_id,
            exc,
        )
        return False


def _parse_label_values(raw_value: str) -> list[str]:
    value = raw_value.strip().strip("-* ")
    if not value:
        return []
    if value.startswith("[") and value.endswith("]"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [
                str(item).strip()
                for item in parsed
                if isinstance(item, (str, int, float)) and str(item).strip()
            ]
    return [
        item.strip()
        for item in re.split(r"[,，、;；\n]+", value)
        if item.strip()
    ]


def extract_labeled_profile_fields(content: str) -> dict[str, list[str]]:
    """Extract explicitly labelled profile values from one user message."""
    matches = list(_LABEL_PATTERN.finditer(content))
    output: dict[str, list[str]] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        field_name = _PROFILE_LABEL_ALIASES[match.group("label").casefold()]
        values = _parse_label_values(content[match.end():end])
        if values:
            output.setdefault(field_name, []).extend(values)
    return {
        field_name: _deduplicate(values, 20)
        for field_name, values in output.items()
    }


def extract_profile_suggestions(
    thread_id: str,
    user_message: MessageRecord | str,
    report: RecommendationReport | None = None,
    sources: Sequence[RecommendationSource] | None = None,
    store: ConversationStore | None = None,
) -> list[ProfileSuggestion]:
    """Create pending global-profile suggestions from explicit user labels."""
    del report, sources
    active_store = _store_or_default(store)
    content = (
        user_message.content
        if isinstance(user_message, MessageRecord)
        else str(user_message)
    )
    source_message_id = (
        user_message.id if isinstance(user_message, MessageRecord) else None
    )
    fields = extract_labeled_profile_fields(content)
    if not fields:
        return []

    pending = active_store.list_profile_suggestions(status="pending")
    existing = {
        (
            suggestion.field_key,
            json.dumps(suggestion.value, ensure_ascii=False, sort_keys=True),
        )
        for suggestion in pending
    }
    created: list[ProfileSuggestion] = []
    for field_name, values in fields.items():
        value: Any = values[0] if len(values) == 1 else values
        key = (
            field_name,
            json.dumps(value, ensure_ascii=False, sort_keys=True),
        )
        if key in existing:
            continue
        suggestion = active_store.create_profile_suggestion(
            field_key=field_name,
            value=value,
            source_thread_id=thread_id,
            source_message_id=source_message_id,
        )
        existing.add(key)
        created.append(suggestion)
    return created
