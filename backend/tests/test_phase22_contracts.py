from types import SimpleNamespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
import pytest
from pydantic import ValidationError
from app.schemas import RunCreate, FinalAnswer
from app.repositories.conversation import ConversationRepository
from app.mcp_tools import server
from app.mcp_tools.security import operation_id
from app.mcp_tools.contracts import ToolFailure, CONTRACT_VERSION

def test_defaults_and_limits():
    assert RunCreate(goal="hi").research_options.model_dump() == {"allow_external_search": False, "retrieval_top_k": 5, "selected_paper_ids": [], "selected_material_ids": []}
    with pytest.raises(ValidationError):
        RunCreate(goal="hi", research_options={"retrieval_top_k": 21})
    assert FinalAnswer(summary="answer").experiments == []
    assert CONTRACT_VERSION == "4"

@pytest.mark.asyncio
async def test_archived_rejects_run():
    repository = ConversationRepository()
    repository.get_thread = AsyncMock(return_value=SimpleNamespace(project_id=None))
    repository.get_thread_for_update = AsyncMock(return_value=SimpleNamespace(user_id="u", archived_at=object()))
    with pytest.raises(ValueError, match="read-only"):
        await repository.create_run(SimpleNamespace(), thread_id="t", user_id="u", goal="hello")

@pytest.mark.asyncio
async def test_rename_and_archive_queue_guard():
    repository = ConversationRepository()
    thread = SimpleNamespace(user_id="u", title="old", metadata_json={}, active_run_id=None)
    repository.get_thread_for_update = AsyncMock(return_value=thread)
    repository.list_runs = AsyncMock(return_value=[SimpleNamespace(status="queued")])
    session = SimpleNamespace(flush=AsyncMock())
    with pytest.raises(ValueError, match="queued"):
        await repository.update_thread(session, "t", user_id="u", archived=True)
    await repository.update_thread(session, "t", user_id="u", title="new")
    assert thread.title == "new"
    assert thread.metadata_json["title_manually_set"]

@pytest.mark.asyncio
@pytest.mark.parametrize("child", [False, True])
async def test_trusted_run_disables_external(child, monkeypatch):
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr(server, "session_scope", scope)
    monkeypatch.setattr(server, "require_run", AsyncMock(return_value=SimpleNamespace(user_id="u", status="running", mode="normal", input_json={"goal": "search papers"})))
    execution = "child" if child else "r"
    with pytest.raises(ToolFailure, match="disabled"):
        await server.execute_tool("external_paper_search", {"query": "q"}, {"run_id": "r", "execution_id": execution, "user_id": "u", "allowed_tools": ["external_paper_search"]}, {"tool_call_id": "c", "operation_id": operation_id("r", execution, "c")})

@pytest.mark.asyncio
async def test_retrieval_limit(monkeypatch):
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr(server, "session_scope", scope)
    monkeypatch.setattr(server, "require_run", AsyncMock(return_value=SimpleNamespace(id="r", thread_id="t", user_id="u", status="running", mode="normal", input_json={"goal": "search", "research_options": {"retrieval_top_k": 2}})))
    monkeypatch.setattr(server, "ensure_operation", AsyncMock(return_value=SimpleNamespace(status="pending")))
    handler = AsyncMock(return_value={"results": [], "evidence": []})
    monkeypatch.setitem(server.HANDLERS, "paper_search", handler)
    await server.execute_tool("paper_search", {"query": "q", "k": 10}, {"run_id": "r", "execution_id": "r", "user_id": "u", "allowed_tools": ["paper_search"]}, {"tool_call_id": "c", "operation_id": operation_id("r", "r", "c")})
    assert handler.await_args.args[0].k == 2

@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_first_run_title_and_snapshot(manual, monkeypatch):
    import app.repositories.conversation as module
    from app.agent.state.definitions import GRAPH_VERSION
    repository = ConversationRepository()
    thread = SimpleNamespace(user_id="u", archived_at=None, graph_version=GRAPH_VERSION,
        project_id=None, next_run_sequence=1, title="manual title" if manual else "Untitled thread",
        metadata_json={"title_manually_set": manual})
    repository.get_thread = AsyncMock(return_value=thread)
    repository.get_thread_for_update = AsyncMock(return_value=thread)
    monkeypatch.setattr(module, "initialize_run", AsyncMock())
    from unittest.mock import Mock
    session = SimpleNamespace(add=Mock())
    goal = "a" * 40 + "\nsecond line"
    run = await repository.create_run(session, thread_id="t", user_id="u", goal=goal,
        input_scope={"research_options": {"retrieval_top_k": 3}})
    assert thread.title == ("manual title" if manual else "a" * 30)
    assert run.input_json["research_options"]["retrieval_top_k"] == 3
