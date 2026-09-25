"""Versioned LangGraph Store memory helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


class MemoryService:
    """Read and write namespaced global, user, and thread memory."""

    def __init__(self, store: Any) -> None:
        self.store = store

    async def load(self, user_id: str, thread_id: str) -> dict[str, Any]:
        return {
            "global_profile": await self._get(
                (user_id, "memory", "global"),
                "profile",
            ),
            "thread_profile": await self._get(
                (user_id, "memory", "thread", thread_id),
                "profile",
            ),
            "summary": await self._get(
                (user_id, "memory", "thread", thread_id),
                "summary",
            ),
        }

    async def save_profile(
        self,
        *,
        user_id: str,
        thread_id: str,
        profile: dict[str, Any],
        scope: str = "thread",
    ) -> None:
        namespace = (
            (user_id, "memory", "global")
            if scope == "global"
            else (user_id, "memory", "thread", thread_id)
        )
        value = {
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
    ) -> None:
        await self.store.aput(
            (user_id, "memory", "thread", thread_id),
            "summary",
            {
                "summary": summary,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def _get(self, namespace: tuple[str, ...], key: str) -> dict[str, Any]:
        item = await self.store.aget(namespace, key)
        if item is None:
            return {}
        value = getattr(item, "value", item)
        return value if isinstance(value, dict) else {}

