"""Authorization and bounded recovery without external infrastructure."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.mcp_tools import server
from app.mcp_tools.contracts import CONTRACTS, ToolFailure, MCPUnavailable
from app.mcp_tools.security import operation_id
from app.repositories.tool_operations import require_run, check_approval
from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.agent.tools.internal import register_internal_tools
from app.config import settings

@pytest.mark.asyncio
@pytest.mark.parametrize("status,owner,cutover", [
    ("cancelled", "u", False), ("completed", "u", False),
    ("running", "other", False), ("running", "u", True),
])
async def test_run_guard(status, owner, cutover):
    run = SimpleNamespace(thread_id="t", user_id="u", status=status,
        state_json={"mcp_cutover_requires_restart": cutover})
    session = SimpleNamespace(get=AsyncMock(side_effect=[run, SimpleNamespace(user_id=owner)]))
    with pytest.raises(ToolFailure):
        await require_run(session, "r")

@pytest.mark.asyncio
@pytest.mark.parametrize("status,owner,digest,expired", [
    ("pending", "u", "h", False), ("reject", "u", "h", False),
    ("approve", "other", "h", False), ("approve", "u", "tamper", False),
    ("approve", "u", "h", True),
])
async def test_bound_approval_guard(status, owner, digest, expired):
    approval = SimpleNamespace(status=status, approver_id=owner, arguments_hash=digest,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=-1 if expired else 1))
    operation = SimpleNamespace(id="o", user_id="u", arguments_hash="h")
    with pytest.raises(ToolFailure):
        await check_approval(SimpleNamespace(scalar=AsyncMock(return_value=approval)), operation)

@pytest.mark.asyncio
async def test_server_checks_user_and_hidden_tools_before_business(monkeypatch):
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr(server, "session_scope", scope)
    run = SimpleNamespace(id="r", user_id="u", thread_id="t", status="running",
        mode="normal", input_json={"goal": "analyse papers"})
    monkeypatch.setattr(server, "require_run", AsyncMock(return_value=run))
    ensure = AsyncMock()
    monkeypatch.setattr(server, "ensure_operation", ensure)
    for name, user, args in [("list_papers", "other", {}),
        ("external_paper_search", "u", {"query": "test"})]:
        with pytest.raises(ToolFailure) as failure:
            await server.execute_tool(name, args, {"run_id": "r", "execution_id": "r",
                "user_id": user, "allowed_tools": [name]},
                {"tool_call_id": "c", "operation_id": operation_id("r", "r", "c")})
        assert failure.value.code == "forbidden"
    ensure.assert_not_called()

@pytest.mark.asyncio
async def test_child_write_denied_without_database():
    args = dict(relation_type="BELONGS_TO", source_type="Paper", source_id="p",
        target_type="Direction", target_id="d")
    with pytest.raises(ToolFailure) as failure:
        await server.execute_tool("paper_relation_create", args,
            {"run_id": "r", "execution_id": "child", "allowed_tools": ["paper_relation_create"]},
            {"tool_call_id": "c", "operation_id": operation_id("r", "child", "c")})
    assert failure.value.code == "forbidden"

@pytest.mark.asyncio
async def test_lost_response_recovers_committed_result():
    manager = MCPClientManager()
    @asynccontextmanager
    async def broken(*args):
        raise ConnectionError()
        yield
    manager.session = broken
    manager.query_operation = AsyncMock(return_value={"status": "succeeded",
        "result": {"relation": {"id": 1}, "operation_id": "o", "evidence": []}})
    args = CONTRACTS["paper_relation_create"].args(relation_type="BELONGS_TO",
        source_type="Paper", source_id="p", target_type="Direction", target_id="d")
    result = await manager.execute("paper_relation_create", args, ToolContext(run_id="r", tool_call_id="c"))
    assert result["relation"]["id"] == 1
    manager.query_operation.assert_awaited_once()

@pytest.mark.asyncio
async def test_read_outage_has_bounded_attempts():
    manager = MCPClientManager()
    attempts = []
    @asynccontextmanager
    async def broken(*args):
        attempts.append(1)
        raise ConnectionError()
        yield
    manager.session = broken
    with pytest.raises(MCPUnavailable):
        await manager.execute("list_papers", CONTRACTS["list_papers"].args(), ToolContext(run_id="r", tool_call_id="c"))
    assert len(attempts) == 2

def test_no_local_business_fallback_and_output_limit(monkeypatch):
    registry = register_internal_tools(ToolRegistry())
    assert [tool.name for tool in registry.list()] == ["request_additional_info"]
    monkeypatch.setattr(settings, "mcp_result_max_bytes", 100)
    with pytest.raises(ToolFailure) as failure:
        server.checked_output("list_papers", {"papers": [{"text": "x" * 200}]}, "o")
    assert failure.value.code == "result_too_large"

@pytest.mark.asyncio
async def test_cutover_requires_maintenance_flags(monkeypatch):
    from app.mcp_tools.cutover import cutover
    monkeypatch.setattr(settings, "accept_new_runs", True)
    with pytest.raises(RuntimeError):
        await cutover(workers_stopped=True)
    monkeypatch.setattr(settings, "accept_new_runs", False)
    with pytest.raises(RuntimeError):
        await cutover(workers_stopped=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["create_run", "resume_run", "retry_run"])
async def test_maintenance_blocks_execution_endpoints(monkeypatch, name):
    from fastapi import HTTPException
    from app.api import runs
    monkeypatch.setattr(settings, "accept_new_runs", False)
    kwargs = {"session": None, "current_user": None}
    if name == "create_run":
        kwargs.update(thread_id="t", payload=None)
    else:
        kwargs["run_id"] = "r"
        if name == "resume_run":
            kwargs["payload"] = None
    with pytest.raises(HTTPException) as error:
        await getattr(runs, name)(**kwargs)
    assert error.value.status_code == 503

@pytest.mark.asyncio
async def test_child_inherits_only_parent_remote_read_tools(monkeypatch):
    from app.agent.subagents import executor
    from app.agent.tools.capabilities import ToolSpec
    observed = []
    class Child:
        def __init__(self, **kwargs):
            assert kwargs["allowed_tools"] == {"list_papers"}
            assert kwargs["graph_kind"] == "subagent"
        async def invoke(self, **kwargs):
            observed.append(kwargs)
            return {"final_answer": {"summary": "done"}, "evidence": []}
    monkeypatch.setattr(executor, "AgentRuntime", Child)
    registry = ToolRegistry()
    for name, remote, read_only in [("list_papers", True, True),
        ("paper_relation_create", True, False), ("delegate_subagent", False, True)]:
        registry.register(ToolSpec(name=name, description=name, args_schema=CONTRACTS["list_papers"].args,
            handler=AsyncMock(), remote=remote, read_only=read_only))
    from langgraph.checkpoint.memory import InMemorySaver
    worker = executor.SubagentExecutor(SimpleNamespace(model=None, tools=registry,
        checkpointer=InMemorySaver(), store=None, events=None))
    context = ToolContext(run_id="r", tool_call_id="c", user_id="u", allowed_tools=[tool.name for tool in registry.list()])
    for _ in range(2):
        await worker.run(executor.SubagentArgs(goal="analyse papers"), context)
    assert observed[0]["run_id"] == observed[1]["run_id"] != "r"
    assert observed[0]["root_run_id"] == "r" and observed[0]["read_only_scope"] is True

def test_concurrent_runs_have_separate_event_sinks(monkeypatch):
    from app.agent.runtime import run_manager
    monkeypatch.setattr(run_manager, "AgentRuntime", lambda **kwargs: SimpleNamespace(**kwargs))
    base = SimpleNamespace(model=None, tools=None, checkpointer=None, store=None,
        middleware=[], allowed_tools=None, graph_kind="main")
    manager = run_manager.RunManager(base)
    assert manager._runtime_for("a").events.run_id == "a"
    assert manager._runtime_for("b").events.run_id == "b"
    assert manager._runtime_for("a").graph_kind == "main"
    assert manager._runtime_for("a") is not manager._runtime_for("b")
