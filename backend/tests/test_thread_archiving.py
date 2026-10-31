from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.repositories.conversation import ConversationRepository


@pytest.mark.asyncio
@pytest.mark.parametrize("statuses,delivery,active,blocked", [
    ([], "pending", None, False),
    (["interrupted"], "pending", None, False),
    (["failed", "interrupted", "cancelled"], "pending", None, False),
    (["completed", "interrupted"], "delivered", None, False),
    (["completed", "interrupted"], "pending", None, True),
    (["completed"], "waiting", None, True),
    (["interrupted", "queued"], "pending", None, True),
    (["running"], "pending", None, True),
    (["waiting_for_approval"], "pending", None, True),
    (["waiting_for_input"], "pending", None, True),
    (["unknown"], "pending", None, True),
    (["interrupted"], "pending", "run", True),
])
async def test_archive_accepts_stopped_runs_and_preserves_work_guards(statuses, delivery, active, blocked):
    repo = ConversationRepository()
    thread = SimpleNamespace(user_id="owner", active_run_id=active, archived_at=None)
    repo.get_thread_for_update = AsyncMock(return_value=thread)
    repo.list_runs = AsyncMock(return_value=[
        SimpleNamespace(status=status, delivery_status=delivery) for status in statuses
    ])
    session = SimpleNamespace(flush=AsyncMock())
    if blocked:
        with pytest.raises(ValueError, match="active, queued or undelivered"):
            await repo.update_thread(session, "thread", user_id="owner", archived=True)
        assert thread.archived_at is None
        session.flush.assert_not_awaited()
    else:
        assert await repo.update_thread(session, "thread", user_id="owner", archived=True) is thread
        assert thread.archived_at is not None
        session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_archive_requires_owner():
    repo = ConversationRepository()
    repo.get_thread_for_update = AsyncMock(return_value=SimpleNamespace(user_id="other"))
    repo.list_runs = AsyncMock()
    with pytest.raises(ValueError, match="Thread not found"):
        await repo.update_thread(SimpleNamespace(), "thread", user_id="owner", archived=True)
    repo.list_runs.assert_not_awaited()
