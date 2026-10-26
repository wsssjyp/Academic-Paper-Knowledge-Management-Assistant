from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.threads import delete_thread
from app.repositories.conversation import ConversationRepository


@pytest.mark.asyncio
@pytest.mark.parametrize("archived,owner,runs,active,error", [
    (True, "owner", [], None, None),
    (True, "owner", [SimpleNamespace(status="interrupted", delivery_status="pending")], None, None),
    (True, "owner", [SimpleNamespace(status="interrupted", delivery_status="pending")], "run", "未结束"),
    (False, "owner", [], None, "仅已归档"),
    (True, "other", [], None, "Thread not found"),
    (True, "owner", [SimpleNamespace(status="queued")], None, "未结束"),
    (True, "owner", [SimpleNamespace(status="completed", delivery_status="pending")], None, "未交付"),
    (True, "owner", [], "run", "未结束"),
])
async def test_delete_guards_and_preserves_project_records(archived, owner, runs, active, error):
    repo = ConversationRepository()
    thread = SimpleNamespace(user_id=owner, archived_at=object() if archived else None,
        active_run_id=active, metadata_json={"existing": True})
    repo.get_thread_for_update = AsyncMock(return_value=thread)
    repo.list_runs = AsyncMock(return_value=runs)
    session = SimpleNamespace(flush=AsyncMock(), delete=AsyncMock())
    if error:
        with pytest.raises(ValueError, match=error):
            await repo.delete_thread(session, "thread", user_id="owner")
        session.flush.assert_not_awaited()
    else:
        await repo.delete_thread(session, "thread", user_id="owner")
        assert thread.metadata_json["deleted_at"] and thread.metadata_json["existing"]
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error,code", [(None, 204), ("Thread not found", 404), ("仅已归档会话可以删除", 409)])
async def test_delete_endpoint_statuses(monkeypatch, error, code):
    from app.api.threads import conversation_repository
    handler = AsyncMock(side_effect=ValueError(error) if error else None)
    monkeypatch.setattr(conversation_repository, "delete_thread", handler)
    if error:
        with pytest.raises(HTTPException) as raised:
            await delete_thread("thread", session=object(), current_user=SimpleNamespace(id="owner"))
        assert raised.value.status_code == code
    else:
        assert (await delete_thread("thread", session=object(), current_user=SimpleNamespace(id="owner"))).status_code == 204
