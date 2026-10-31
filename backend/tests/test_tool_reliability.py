"""Behavioral regressions for tool correction, bounded retry and uncertain writes."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, ConfigDict, Field

from app.agent.governance import Governance
from app.agent.mcp.client import MCPClientManager
from app.agent.runtime.core import AgentRuntime
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.config import settings
from app.mcp_tools.contracts import CONTRACTS, MCPUnavailable
from app.reliability.errors import ReliabilityError, classify
from app.reliability.retry import call_scope, retry_after, wait_retry
from app.reliability.guards import ServiceProtection


@pytest.fixture(autouse=True)
def offline_settings(monkeypatch):
    monkeypatch.setattr(settings, "context_management_enabled", False)
    monkeypatch.setattr(settings, "service_protection_enabled", False)


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=8)


@pytest.mark.asyncio
async def test_validation_is_safe_and_does_not_execute_or_retry():
    handler = AsyncMock()
    spec = ToolSpec(name="lookup", description="lookup", args_schema=Args, handler=handler)
    receipt = await Governance().execute(spec, {"query": "secret-value-that-is-too-long"}, ToolContext())
    assert receipt.error_detail.code == "invalid_arguments"
    assert receipt.error_detail.next_action == "correct_arguments"
    assert receipt.error_detail.field_issues[0]["constraints"]["max_length"] == 8
    assert "secret-value" not in receipt.model_dump_json()
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_transient_read_failure_retries():
    for read_only, failure, expected in [(True, ConnectionError(), 2),
            (True, ValueError("private-provider-message"), 1), (False, ConnectionError(), 1)]:
        handler = AsyncMock(side_effect=failure)
        spec = ToolSpec(name="lookup", description="lookup", args_schema=Args,
            handler=handler, read_only=read_only)
        result = await Governance().execute(spec, {"query": "test"}, ToolContext())
        assert result.status == "error"
        assert handler.await_count == expected
        if not read_only:
            assert result.error_detail.next_action == "reconcile"


def test_retry_after_numeric_date_invalid():
    now = datetime(2026, 10, 29, tzinfo=timezone.utc)
    assert retry_after("3") == 3
    assert retry_after((now + timedelta(seconds=5)).strftime("%a, %d %b %Y %H:%M:%S GMT"), now=now) == 5
    assert retry_after("broken") == 0


def test_sdk_provider_error_code_cannot_override_http_retry_classification():
    from openai import RateLimitError
    response = httpx.Response(429, request=httpx.Request("POST", "http://test"))
    error = RateLimitError("provider-private-message", response=response, body={"code": "rate_limit_exceeded"})
    detail = classify(error)
    assert detail.code == "rate_limited" and detail.retryable
    assert "provider-private" not in detail.model_dump_json()


def test_protection_requires_explicit_finite_quotas():
    from app.config import Settings
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match="explicit quotas"):
        Settings(_env_file=None, service_protection_enabled=True, service_protection_limits={})
    quotas = {name: (1, 2) for name in ["mcp:global", "mcp:user", "mcp:client", "mcp:recovery",
        "embedding", "external:arxiv", "external:openalex", "external:semantic_scholar"]}
    assert Settings(_env_file=None, service_protection_enabled=True, service_protection_limits=quotas)
    with pytest.raises(ValidationError, match="finite"):
        Settings(_env_file=None, service_protection_enabled=True,
            service_protection_limits={**quotas, "embedding": (float("inf"), 2)})


@pytest.mark.asyncio
async def test_wait_honors_server_delay_and_remaining_budget():
    response = httpx.Response(429, headers={"Retry-After": "2"}, request=httpx.Request("GET", "http://test"))
    error = httpx.HTTPStatusError("secret", request=response.request, response=response)
    sleep = AsyncMock()
    with call_scope(5):
        assert await wait_retry(error, 0, sleep=sleep, uniform=lambda a, b: .1) == 2
    sleep.assert_awaited_once_with(2)
    with call_scope(.1), pytest.raises(ReliabilityError, match="budget"):
        await wait_retry(error, 0, sleep=sleep)
    assert sleep.await_count == 1


class ScriptedModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.inputs = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.inputs.append(messages)
        return next(self.responses)


def call(identifier, args, name="lookup"):
    return {"name": name, "id": identifier, "args": args, "type": "tool_call"}


def runtime(responses, *, approval=False):
    registry = ToolRegistry()
    handler = AsyncMock(return_value={"evidence": []})
    registry.register(ToolSpec(name="lookup", description="lookup", args_schema=Args,
        handler=handler, requires_approval=approval, read_only=not approval))
    model = ScriptedModel(responses)
    return AgentRuntime(model=model, tools=registry, checkpointer=InMemorySaver()), handler, model


FINAL = AIMessage(content='{"summary":"done","claims":[],"citations":[]}')


@pytest.mark.asyncio
async def test_invalid_write_skips_approval_and_model_can_correct():
    agent, handler, model = runtime([AIMessage(content="", tool_calls=[call("bad", {})]),
        AIMessage(content="", tool_calls=[call("good", {"query": "test"})]), FINAL], approval=True)
    paused = await agent.invoke(run_id="r", thread_id="t", user_id="u", goal="write data")
    assert paused["__interrupt__"][0].value["tool_call_id"] == "good"
    handler.assert_not_awaited()
    result = await agent.resume(run_id="r", resume={"approved": True})
    assert [r["status"] for r in result["receipts"]] == ["error", "ok"]
    assert result["budget_state"]["validation_errors"] == 1
    assert any(isinstance(m, ToolMessage) and json.loads(m.content)["error_detail"]["code"] == "invalid_arguments"
        for m in model.inputs[1])
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_mixed_invalid_valid_write_approves_only_valid_call():
    agent, handler, _ = runtime([AIMessage(content="", tool_calls=[call("bad", {}),
        call("good", {"query": "test"})]), FINAL], approval=True)
    paused = await agent.invoke(run_id="r", thread_id="t", user_id="u", goal="write")
    assert [c["tool_call_id"] for c in paused["__interrupt__"][0].value["tool_calls"]] == ["good"]
    result = await agent.resume(run_id="r", resume={"approved": True})
    assert len(result["receipts"]) == 2
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_json_is_feedback_not_final_answer():
    malformed = AIMessage(content="", invalid_tool_calls=[{"id": "bad", "name": "lookup",
        "args": '{"query":', "error": "parse failed", "type": "invalid_tool_call"}])
    agent, handler, _ = runtime([malformed, FINAL])
    result = await agent.invoke(run_id="r", thread_id="t", user_id="u", goal="find")
    assert result["receipts"][0]["error_detail"]["code"] == "invalid_json"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_correction_limit_persists_between_graph_steps():
    agent, handler, _ = runtime([AIMessage(content="", tool_calls=[call(str(i), {})]) for i in range(3)])
    with pytest.raises(ReliabilityError, match="correction limit"):
        await agent.invoke(run_id="r", thread_id="t", user_id="u", goal="find")
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_server_reported_unknown_stops_without_resubmission():
    manager = MCPClientManager()
    submit = AsyncMock(return_value=SimpleNamespace(isError=True,
        structuredContent={"error": {"code": "unknown_result", "message": "uncertain"}}))
    @asynccontextmanager
    async def session(*args):
        yield SimpleNamespace(call_tool=submit)
    manager.session = session
    with pytest.raises(MCPUnavailable) as error:
        await manager.execute("paper_relation_create", CONTRACTS["paper_relation_create"].args(
            relation_type="BELONGS_TO", source_type="Paper", source_id="p", target_type="Direction", target_id="d"),
            ToolContext(run_id="r", tool_call_id="c"))
    assert error.value.detail.next_action == "reconcile"
    submit.assert_awaited_once()


@pytest.mark.asyncio
async def test_distributed_guard_never_falls_back_on_redis_failure(monkeypatch):
    monkeypatch.setattr(settings, "service_protection_enabled", True)
    monkeypatch.setattr(settings, "service_protection_limits", {"test": (1, 1)})
    guard = ServiceProtection(SimpleNamespace(eval=AsyncMock(side_effect=ConnectionError())))
    with pytest.raises(ReliabilityError, match="protection"):
        async with guard.protect("test"):
            pytest.fail("A protected dependency ran while Redis was unavailable")


@pytest.mark.asyncio
async def test_cancelled_read_is_never_retried():
    handler = AsyncMock(side_effect=asyncio.CancelledError)
    spec = ToolSpec(name="lookup", description="lookup", args_schema=Args, handler=handler)
    with pytest.raises(asyncio.CancelledError):
        await Governance().execute(spec, {"query": "test"}, ToolContext())
    assert handler.await_count == 1


@pytest.mark.asyncio
async def test_restored_attempt_budget_prevents_fresh_transport_attempts():
    manager = MCPClientManager()
    manager.query_operation = AsyncMock(return_value={"status": "not_started"})
    manager.session = AsyncMock(side_effect=AssertionError("Transport must not run"))
    with call_scope(5, attempts=2), pytest.raises(MCPUnavailable):
        await manager.execute("list_papers", CONTRACTS["list_papers"].args(),
            ToolContext(run_id="r", tool_call_id="c"))
    manager.session.assert_not_called()


@pytest.mark.asyncio
async def test_external_search_does_not_retry_entire_source_group():
    manager = MCPClientManager()
    submit = AsyncMock(side_effect=ConnectionError())
    @asynccontextmanager
    async def session(*args):
        yield SimpleNamespace(call_tool=submit)
    manager.session = session
    manager.query_operation = AsyncMock(return_value={"status": "not_started"})
    with pytest.raises(MCPUnavailable):
        await manager.execute("external_paper_search", CONTRACTS["external_paper_search"].args(query="test"),
            ToolContext(run_id="r", tool_call_id="c"))
    submit.assert_awaited_once()


@pytest.mark.asyncio
async def test_successful_source_is_not_repeated_when_another_source_retries():
    from app.services.paper_search import ExternalPaperSearchService
    service = ExternalPaperSearchService()
    calls = {"arxiv": 0, "openalex": 0}
    async def one(client, source, query, limit):
        calls[source] += 1
        if source == "openalex" and calls[source] == 1:
            raise ConnectionError()
        return []
    service._search_one = one
    result = await service.search("test", sources=list(calls))
    assert calls == {"arxiv": 1, "openalex": 2}
    assert result.source_attempts == calls and not result.errors


@pytest.mark.asyncio
async def test_nested_agent_tools_have_separate_attempt_budgets():
    manager = MCPClientManager()
    manager.query_operation = AsyncMock(return_value={"status": "not_started"})
    submit = AsyncMock(return_value=SimpleNamespace(isError=False, structuredContent={"papers": []}))
    @asynccontextmanager
    async def session(*args):
        yield SimpleNamespace(call_tool=submit)
    manager.session = session
    async def handler(args, context):
        return await manager.execute("list_papers", args, context)
    spec = ToolSpec(name="list_papers", description="list", args_schema=CONTRACTS["list_papers"].args,
        handler=handler, remote=True)
    governance = Governance()
    with call_scope(10, attempts=1) as parent:
        for identifier in ("one", "two"):
            result = await governance.execute(spec, {}, ToolContext(run_id="child", tool_call_id=identifier))
            assert result.status == "ok"
        assert parent.attempts == 1
    assert submit.await_count == governance.budget.transport_attempts == 2


@pytest.mark.asyncio
async def test_stream_consumer_recovers_initial_redis_failure_and_stops(monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError
    from app.services import redis_streams
    stop = asyncio.Event()
    client = SimpleNamespace(xgroup_create=AsyncMock(side_effect=[RedisConnectionError(), True]),
        xreadgroup=AsyncMock(return_value=[("s", [("1-0", {"payload": '{"run_id":"r"}'})])]),
        xack=AsyncMock(side_effect=RedisConnectionError()), aclose=AsyncMock())
    monkeypatch.setattr(redis_streams, "redis_client", lambda: client)
    handler = AsyncMock(side_effect=lambda payload: stop.set())
    await asyncio.wait_for(redis_streams.consume(stream="s", group="g", consumer="c",
        handler=handler, stop_event=stop), 2)
    assert client.xgroup_create.await_count == 2
    handler.assert_awaited_once_with({"run_id": "r"})
    client.aclose.assert_awaited_once()
