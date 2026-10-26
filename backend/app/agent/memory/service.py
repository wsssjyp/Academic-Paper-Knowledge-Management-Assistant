"""Versioned LangGraph Store memory helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


class MemoryService:
    """Read and write namespaced global, user, and thread memory."""

    def __init__(self, store: Any) -> None:
        self.store = store

    async def load(self, user_id: str, thread_id: str) -> dict[str, Any]:
        # Global reads have no thread namespace. LangGraph rejects empty labels.
        thread_id = thread_id.strip()
        return {
            "global_profile": await self._get(
                (user_id, "memory", "global"),
                "profile",
            ),
            "thread_profile": await self._get(
                (user_id, "memory", "thread", thread_id),
                "profile",
            ) if thread_id else {},
            "summary": await self._get(
                (user_id, "memory", "thread", thread_id),
                "summary",
            ) if thread_id else {},
            "suggestions": await self.list_suggestions(user_id, thread_id),
        }

    async def save_profile(
        self,
        *,
        user_id: str,
        thread_id: str,
        profile: dict[str, Any],
        scope: str = "thread",
    ) -> None:
        if scope not in {"global", "thread"}:
            raise ValueError("Invalid profile scope")
        thread_id = thread_id.strip()
        if scope == "thread" and not thread_id:
            raise ValueError("A thread is required for a thread profile")
        namespace = (
            (user_id, "memory", "global")
            if scope == "global"
            else (user_id, "memory", "thread", thread_id)
        )
        existing = await self._get(namespace, "profile")
        value = {
            **existing,
            **profile,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        await self.store.aput(namespace, "profile", value)

    async def save_summary(
        self,
        *,
        user_id: str,
        thread_id: str,
        summary: str,
        source_refs: list[str] | None = None,
    ) -> None:
        namespace = (user_id, "memory", "thread", thread_id)
        existing = await self._get(namespace, "summary")
        version = int(existing.get("version", 0)) + 1
        await self.store.aput(
            namespace,
            "summary",
            {
                "summary": summary,
                "version": version,
                "source_refs": source_refs or [],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def save_suggestions(
        self,
        *,
        user_id: str,
        thread_id: str,
        suggestions: list[dict[str, Any]],
        scope: str = "thread",
    ) -> list[dict[str, Any]]:
        if not thread_id.strip():
            raise ValueError("A thread is required for research suggestions")
        namespace = (user_id, "memory", "suggestions", thread_id)
        existing = await self.store.aget(namespace, "items")
        existing_value = getattr(existing, "value", {}) if existing is not None else {}
        existing_items = (
            list(existing_value.get("items", []))
            if isinstance(existing_value, dict)
            else []
        )
        now = datetime.now(timezone.utc).isoformat()
        created = [
            {
                "id": str(uuid4()),
                "status": "pending",
                "scope": scope,
                "created_at": now,
                **suggestion,
            }
            for suggestion in suggestions
            if isinstance(suggestion, dict)
            and str(suggestion.get("field") or "").strip()
        ]
        if not created:
            return []
        await self.store.aput(
            namespace,
            "items",
            {"items": [*existing_items, *created], "updated_at": now},
        )
        return created

    async def list_suggestions(
        self,
        user_id: str,
        thread_id: str,
        *,
        status: str | None = "pending",
    ) -> list[dict[str, Any]]:
        if not thread_id.strip():
            # Suggestions retain their existing per-thread namespaces. Do not
            # invent a shared sentinel that can merge unrelated histories.
            return []
        item = await self.store.aget(
            (user_id, "memory", "suggestions", thread_id),
            "items",
        )
        value = getattr(item, "value", {}) if item is not None else {}
        items = value.get("items", []) if isinstance(value, dict) else []
        if status is None:
            return list(items)
        return [
            suggestion
            for suggestion in items
            if isinstance(suggestion, dict)
            and suggestion.get("status") == status
        ]

    async def decide_suggestion(
        self,
        *,
        user_id: str,
        thread_id: str,
        suggestion_id: str,
        action: str,
    ) -> dict[str, Any] | None:
        if not thread_id.strip():
            raise ValueError("A thread is required for a suggestion decision")
        namespace = (user_id, "memory", "suggestions", thread_id)
        item = await self.store.aget(namespace, "items")
        value = getattr(item, "value", {}) if item is not None else {}
        items = list(value.get("items", [])) if isinstance(value, dict) else []
        selected: dict[str, Any] | None = None
        for suggestion in items:
            if not isinstance(suggestion, dict):
                continue
            if suggestion.get("id") != suggestion_id:
                continue
            selected = {**suggestion, "status": action}
            break
        if selected is None:
            return None
        if action == "apply":
            field = str(selected.get("field") or "").strip()
            value_to_apply = selected.get("value")
            if field:
                await self.save_profile(
                    user_id=user_id,
                    thread_id=thread_id,
                    profile={field: value_to_apply},
                    scope=str(selected.get("scope") or "thread"),
                )
        await self.store.aput(
            namespace,
            "items",
            {
                "items": [
                    selected if suggestion.get("id") == suggestion_id else suggestion
                    for suggestion in items
                    if isinstance(suggestion, dict)
                ],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return selected

    async def _get(self, namespace: tuple[str, ...], key: str) -> dict[str, Any]:
        item = await self.store.aget(namespace, key)
        if item is None:
            return {}
        value = getattr(item, "value", item)
        return value if isinstance(value, dict) else {}

