"""Small offline regressions; transaction serialization is modeled, not a PG acceptance test."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext
from app.mcp_tools import server
from app.mcp_tools.contracts import CONTRACTS, MCPUnavailable, ToolFailure
from app.mcp_tools.security import argument_hash, operation_id
from app.repositories import tool_operations


NAME = "paper_relation_create"
ARGS = CONTRACTS[NAME].args(relation_type="BELONGS_TO", source_type="Paper",
                            source_id="p", target_type="Direction", target_id="d")
IDENTIFIER = operation_id("r", "r", "c")
CLAIMS = {"run_id": "r", "execution_id": "r", "user_id": "u", "allowed_tools": [NAME]}
META = {"tool_call_id": "c", "operation_id": IDENTIFIER}


@pytest.fixture
def writes(monkeypatch):
    """Use actual claim/owner logic with a transactional fake and serialized locks."""
    state = SimpleNamespace(operation=SimpleNamespace(id=IDENTIFIER, status="pending",
        arguments_hash=argument_hash(ARGS.model_dump()), tool_name=NAME,
        attempt_id=None, started_at=None, result=None, error=None))
    mutex = asyncio.Lock()
    committed = []

    @asynccontextmanager
    async def scope():
        async with mutex:
            before = deepcopy(state.operation)
            try:
                yield SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=None), get=AsyncMock(
                    side_effect=lambda *a, **kw: state.operation))
            except BaseException:
                state.operation = before
                raise
            else:
                committed.append(state.operation.status)

    run = SimpleNamespace(id="r", user_id="u", thread_id="t", status="running",
                          mode="complex", input_json={"goal": "create relation"})
    monkeypatch.setattr(server, "session_scope", scope)
    monkeypatch.setattr(server, "require_run", AsyncMock(return_value=run))
    monkeypatch.setattr(tool_operations, "check_approval", AsyncMock())
    return state, committed


async def submit():
    return await server.execute_tool(NAME, ARGS.model_dump(), CLAIMS, META)


@pytest.mark.asyncio
async def test_concurrent_submissions_call_business_once_after_claim_commit(writes, monkeypatch):
    state, committed = writes
    entered, finish = asyncio.Event(), asyncio.Event()

    async def business(*args):
        assert committed == ["executing"]
        assert state.operation.attempt_id
        entered.set()
        await finish.wait()
        return {"relation": {"id": "relation-1"}}

    handler = AsyncMock(side_effect=business)
    monkeypatch.setattr(server, "write_business", handler)
    first = asyncio.create_task(submit())
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(submit())
    finish.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), 2)
    assert results[0] == results[1]
    assert state.operation.status == "succeeded"
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_external_success_then_local_failure_blocks_replay(writes, monkeypatch):
    state, _ = writes
    external_effects = []

    async def external_success(*args):
        external_effects.append("created")
        # External success cannot be rolled back with the local transaction.
        # An invalid receipt fails validation AFTER the external call returned.
        return {}

    monkeypatch.setattr(server, "write_business", external_success)
    with pytest.raises(ToolFailure, match="validation"):
        await submit()
    assert state.operation.status == "unknown"
    with pytest.raises(ToolFailure, match="reconciliation"):
        await submit()
    assert external_effects == ["created"]


@pytest.mark.asyncio
async def test_cancellation_preserves_unknown_claim(writes, monkeypatch):
    monkeypatch.setattr(server, "write_business", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await submit()
    assert writes[0].operation.status == "unknown"
    assert writes[0].operation.attempt_id


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["executing", "unknown", "failed"])
async def test_recovered_or_already_claimed_operation_cannot_execute(writes, monkeypatch, status):
    state, _ = writes
    state.operation.status = status
    handler = AsyncMock()
    monkeypatch.setattr(server, "write_business", handler)
    with pytest.raises(ToolFailure) as exc:
        await submit()
    assert exc.value.code == "unknown_result"
    handler.assert_not_called()
    # A non-owner error handler cannot turn executing/unknown into retryable failed.
    await server.record_failure(NAME, ARGS.model_dump(), CLAIMS, META, "timeout")
    assert state.operation.status == status


@pytest.mark.asyncio
async def test_changed_arguments_fail_before_claim(writes, monkeypatch):
    handler = AsyncMock()
    monkeypatch.setattr(server, "write_business", handler)
    with pytest.raises(ToolFailure) as exc:
        await server.execute_tool(NAME, {**ARGS.model_dump(), "target_id": "other"}, CLAIMS, META)
    assert exc.value.code == "operation_conflict"
    assert writes[0].operation.status == "pending"
    handler.assert_not_called()


def test_stale_owner_cannot_finalize():
    with pytest.raises(ToolFailure):
        tool_operations.require_write_owner(SimpleNamespace(status="executing", attempt_id="new"), "old")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "not_started", "executing", "unknown", "failed"])
async def test_client_never_replays_unconfirmed_write(status):
    manager = MCPClientManager()
    attempts = []

    @asynccontextmanager
    async def broken(*args):
        attempts.append(1)
        raise ConnectionError("lost response")
        yield

    manager.session = broken
    manager.query_operation = AsyncMock(return_value={"status": status, "error": "timeout"})
    with pytest.raises(MCPUnavailable, match="reconciliation"):
        await manager.execute(NAME, ARGS, ToolContext(run_id="r", tool_call_id="c"))
    assert len(attempts) == 1
