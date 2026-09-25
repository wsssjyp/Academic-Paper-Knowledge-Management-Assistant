"""Event sinks for append-only Agent observability."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol


class EventSink(Protocol):
    async def emit(self, event_type: str, payload: dict[str, Any]) -> None: ...


class InMemoryEventSink:
    """Collect events for tests and local synchronous runs."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))


class CallbackEventSink:
    """Forward events to an async callback."""

    def __init__(
        self,
        callback: Callable[[str, dict[str, Any]], Awaitable[None]],
    ) -> None:
        self._callback = callback

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        await self._callback(event_type, payload)


class CompositeEventSink:
    """Fan out one event to multiple sinks."""

    def __init__(self, *sinks: EventSink) -> None:
        self._sinks = sinks

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        for sink in self._sinks:
            await sink.emit(event_type, payload)

