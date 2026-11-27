from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import graph_sync


@pytest.mark.asyncio
@pytest.mark.parametrize("attempts", [0, 4])
async def test_projection_failure_commits_retry_or_terminal_diagnostic(monkeypatch, attempts):
    row = SimpleNamespace(target_id="paper-1", execution_attempts=attempts, consumed_at=None)
    sql = AsyncMock()
    events = []

    @asynccontextmanager
    async def session_scope():
        yield sql
        events.append("commit")

    @asynccontextmanager
    async def context(*args):
        yield

    async def ack():
        assert events[-1] == "commit"
        events.append("ack")

    retry = AsyncMock()
    diagnostic = AsyncMock()
    monkeypatch.setattr(graph_sync, "session_scope", session_scope)
    monkeypatch.setattr(graph_sync, "paper_claim", context)
    monkeypatch.setattr(graph_sync, "driver", context)
    monkeypatch.setattr(graph_sync, "consume_intent", AsyncMock(side_effect=[row, row]))
    monkeypatch.setattr(graph_sync, "project_current_paper", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(graph_sync, "schedule", retry)
    monkeypatch.setattr(graph_sync, "schedule_diagnostic", diagnostic)
    monkeypatch.setattr(graph_sync, "utcnow", lambda: datetime(2026, 11, 16, tzinfo=timezone.utc))

    await graph_sync.handle_projection("dispatch", ack)

    assert row.consumed_at is not None
    assert row.execution_attempts == attempts + 1
    assert events == ["commit", "commit", "ack"]
    assert retry.await_count == (1 if attempts == 0 else 0)
    assert diagnostic.await_count == (1 if attempts == 4 else 0)
    if attempts == 0:
        assert retry.call_args.kwargs["execution_attempts"] == 1
        assert (retry.call_args.kwargs["when"] - row.consumed_at).total_seconds() == 10


@pytest.mark.asyncio
async def test_duplicate_dispatch_is_rechecked_under_paper_lock(monkeypatch):
    @asynccontextmanager
    async def context(*args):
        yield AsyncMock()

    monkeypatch.setattr(graph_sync, "session_scope", context)
    monkeypatch.setattr(graph_sync, "paper_claim", context)
    monkeypatch.setattr(graph_sync, "consume_intent", AsyncMock(side_effect=[
        SimpleNamespace(target_id="paper-1"), None,
    ]))
    project = AsyncMock()
    monkeypatch.setattr(graph_sync, "project_current_paper", project)
    await graph_sync.handle_projection("dispatch")
    project.assert_not_awaited()
