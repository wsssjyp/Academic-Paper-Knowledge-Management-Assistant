"""Real HTTP MCP tests; business/storage are isolated test doubles."""
import asyncio
import socket
import time
from contextlib import asynccontextmanager
import httpx
import pytest
import uvicorn
from pydantic import ValidationError
from app.config import settings
from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.mcp_tools import server as server_module
from app.mcp_tools.contracts import CONTRACTS, MCPUnavailable, ToolFailure
from app.mcp_tools.security import issue_token, verify_token, operation_id

@asynccontextmanager
async def running_server(monkeypatch):
    monkeypatch.setattr(settings, "mcp_internal_secret", "test-only-internal-secret-with-32-characters")
    monkeypatch.setattr(settings, "mcp_servers", "")
    monkeypatch.setattr(settings, "mcp_tool_allowlist", "")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    sock.setblocking(False)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(server_module.create_app(), log_level="error", lifespan="on"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            if task.done():
                await task
            await asyncio.sleep(0.01)
        assert server.started
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()

@pytest.mark.asyncio
async def test_real_http_discovery_call_and_evidence(monkeypatch):
    calls = []
    async def execute(name, arguments, claims, meta):
        calls.append((name, arguments, claims, meta))
        return {"chunks": [], "evidence": [{"id": "chunk-1", "snippet": "evidence"}], "operation_id": meta["operation_id"]}
    monkeypatch.setattr(server_module, "execute_tool", execute)
    async with running_server(monkeypatch) as url:
        registry = ToolRegistry()
        assert set(await MCPClientManager(url).load(registry)) == set(CONTRACTS)
        context = ToolContext(run_id="run-1", user_id="u1", tool_call_id="call-1", allowed_tools=["search_chunks"])
        output = await registry.get("search_chunks").handler(CONTRACTS["search_chunks"].args(query="test"), context)
        assert output["evidence"][0]["id"] == "chunk-1"
        assert calls[0][2]["user_id"] == "u1"
        assert calls[0][3]["operation_id"] == operation_id("run-1", "run-1", "call-1")
        assert "user_id" not in calls[0][1]
        assert all(spec.remote for spec in registry.list())
        async with httpx.AsyncClient() as client:
            assert (await client.post(url + "/", json={})).status_code == 401

@pytest.mark.asyncio
async def test_real_http_error_is_not_success(monkeypatch):
    async def execute(*args):
        raise ToolFailure("forbidden", "Not authorized")
    monkeypatch.setattr(server_module, "execute_tool", execute)
    async with running_server(monkeypatch) as url:
        with pytest.raises(ToolFailure, match="Not authorized"):
            await MCPClientManager(url).execute("list_papers", CONTRACTS["list_papers"].args(), ToolContext(run_id="r", user_id="u", tool_call_id="c", allowed_tools=["list_papers"]))

@pytest.mark.asyncio
async def test_contract_drift_fails_discovery(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(settings, "mcp_internal_secret", "test-only-internal-secret-with-32-characters")
    manager = MCPClientManager()
    @asynccontextmanager
    async def fake_session(*args):
        class EmptySession:
            async def list_tools(self, cursor=None):
                return SimpleNamespace(tools=[], nextCursor=None)
        yield EmptySession()
    manager.session = fake_session
    with pytest.raises(MCPUnavailable):
        await manager.discover()

def test_credentials_and_strict_arguments(monkeypatch):
    monkeypatch.setattr(settings, "mcp_internal_secret", "test-only-internal-secret-with-32-characters")
    token = issue_token({"run_id": "r"})
    assert verify_token(token)["run_id"] == "r"
    for value in (token + "tampered", "!", "a.b", "", "bad.token"):
        with pytest.raises(ToolFailure):
            verify_token(value)
    monkeypatch.setattr(time, "time", lambda: 99999999999)
    with pytest.raises(ToolFailure):
        verify_token(token)
    for contract in CONTRACTS.values():
        assert contract.args.model_json_schema()["additionalProperties"] is False
    with pytest.raises(ValidationError):
        CONTRACTS["list_papers"].args(user_id="other")

@pytest.mark.asyncio
async def test_unknown_outcome_does_not_repeat_write(monkeypatch):
    manager = MCPClientManager()
    attempts = []
    @asynccontextmanager
    async def broken_session(*args):
        attempts.append(1)
        raise ConnectionError("response lost")
        yield
    manager.session = broken_session
    async def unavailable(*args):
        raise ConnectionError()
    manager.query_operation = unavailable
    args = CONTRACTS["paper_relation_create"].args(relation_type="BELONGS_TO", source_type="Paper", source_id="p", target_type="Direction", target_id="d")
    with pytest.raises(MCPUnavailable, match="reconciliation"):
        await manager.execute("paper_relation_create", args, ToolContext(run_id="r", tool_call_id="c"))
    assert len(attempts) == 1
