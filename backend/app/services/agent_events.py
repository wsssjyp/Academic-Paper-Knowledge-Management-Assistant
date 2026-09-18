"""SSE formatting and replay helpers for append-only Agent events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from app.models.agent import AgentEventRecord, RunStatus
from app.repositories.agent import AgentStore, agent_store


def parse_last_event_id(value: str | None) -> int:
    if value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def format_sse_event(event: AgentEventRecord) -> str:
    payload = json.dumps(
        event.payload_json,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        f"id: {event.seq}\n"
        f"event: {event.event_type}\n"
        f"data: {payload}\n\n"
    )


async def stream_run_events(
    run_id: str,
    *,
    after_seq: int = 0,
    store: AgentStore | None = None,
    poll_interval: float = 0.2,
) -> AsyncIterator[str]:
    """Yield historical events, then follow the run until it reaches a terminal state."""
    active_store = store or agent_store
    cursor = max(0, after_seq)
    while True:
        events = active_store.events.list_after(run_id, cursor)
        for event in events:
            cursor = event.seq
            yield format_sse_event(event)
        run = active_store.runs.get(run_id)
        if run is None or run.status in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }:
            return
        await asyncio.sleep(max(0.05, poll_interval))
