"""Opt-in live HTTP/DB/Qdrant/embedding/model acceptance. Disposable DB only."""
import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import httpx
import pytest
import pytest_asyncio
from openai import AsyncOpenAI
from sqlalchemy import select, func
from app.config import settings
from app.db import session_scope, close_db
from app.models.orm import User, Thread, Run, ToolOperation, ToolApproval, PaperRelation, Event
from app.models.paper import ParsedPaper, TagSet
from app.repositories.paper import paper_repository
from app.repositories.tool_operations import prepare_approval, decide_approvals
from app.agent.state.definitions import RunEvent
from app.agent.state.lifecycle import CheckpointObservation, initialize_run, transition_run
from app.services.vector_store import vector_store
from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.mcp_tools.contracts import CONTRACTS, ToolFailure, MCPUnavailable
from app.mcp_tools.security import operation_id
from test_mcp_protocol import running_server

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(
    os.environ.get("TEST_MCP_HTTP_INTEGRATION") != "1", reason="Live acceptance explicitly disabled")]

@pytest.fixture(scope="module")
def event_loop_policy():
    # Match psycopg's documented Windows async requirement.
    if os.name == "nt":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()

@pytest_asyncio.fixture
async def live_embedding_client(monkeypatch):
    # Real requests need more than the SDK's default 5-second connect budget on
    # this acceptance network. Keep pools scoped to each test's event loop.
    async with AsyncOpenAI(api_key=settings.resolved_embedding_api_key,
            base_url=settings.resolved_embedding_base_url,
            timeout=httpx.Timeout(60, connect=30)) as client:
        monkeypatch.setattr(vector_store, "_embedding_client", client)
        yield client


@pytest_asyncio.fixture
async def data(live_embedding_client):
    assert settings.postgres_url.endswith("/mcp_acceptance"), "Use the dedicated acceptance DB"
    assert settings.qdrant_collection.startswith("mcp_acceptance"), "Use an isolated vector collection"
    await close_db()
    identifier = str(uuid4())
    paper = ParsedPaper(paper_id="mcp-" + identifier, title="MCP Acceptance Retrieval Study",
        filename="synthetic-acceptance.pdf", dedup_key=identifier, file_hash=identifier,
        abstract="Hybrid retrieval combines dense embeddings with BM25 sparse retrieval.",
        chunks=["Hybrid retrieval combines dense embeddings with BM25 sparse retrieval. "
                "This synthetic acceptance fixture tests reproducible evidence citations."],
        tags=TagSet(directions=["MCP acceptance"], proposed_methods=["Hybrid retrieval"]))
    async with session_scope() as session:
        session.add(User(id=identifier))
        await session.flush()
        thread = Thread(id=identifier, user_id=identifier, next_run_sequence=2)
        session.add(thread)
        await session.flush()
        run = Run(id=identifier, thread_id=identifier, user_id=identifier, queue_sequence=1,
            lifecycle_revision=0, mode="complex", input_json={"goal": "search and read paper",
                "research_options": {"allow_external_search": True, "retrieval_top_k": 5}}, state_json={})
        session.add(run)
        await initialize_run(session, thread, run)
        await transition_run(session, identifier, RunEvent.CLAIM)
        await paper_repository.upsert_paper(session, paper)
        await paper_repository.replace_chunks(session, paper)
        await vector_store.index_paper(session, paper)
    yield identifier, paper
    await close_db()

def context(identifier, call="c", **extra):
    return ToolContext(run_id=identifier, user_id=identifier, thread_id=identifier,
        tool_call_id=call, allowed_tools=list(CONTRACTS), **extra)

async def approve(identifier, args, call="write"):
    await prepare_approval(identifier, identifier, call, "paper_relation_create", args.model_dump())
    # Tool acceptance uses explicit deterministic Checkpoint observations; this
    # helper does not claim real LangGraph resume acceptance.
    async def observer(run):
        return CheckpointObservation(run.id, f"cp:{call}", (f"approval:{call}",))
    async with session_scope() as session:
        await transition_run(session, identifier, RunEvent.WAIT_APPROVAL, observer=observer)
        run = await session.get(Run, identifier)
        run.checkpoint_id = f"cp:{call}"
        run.state_json = {"interrupt": {"interrupt_id": f"approval:{call}", "type": "approval",
            "tool_calls": [{"tool_call_id": call}]}}
    await decide_approvals(identifier, {call: "approve"}, identifier, observer=observer,
        expected_checkpoint_id=f"cp:{call}", expected_interrupt_id=f"approval:{call}")

def relation_args(paper):
    return CONTRACTS["paper_relation_create"].args(relation_type="BELONGS_TO",
        source_type="Paper", source_id=paper.paper_id, target_type="Direction",
        target_id="MCP acceptance", reason="live acceptance")

async def test_live_business_tools_and_evidence(data, monkeypatch):
    identifier, paper = data
    async with running_server(monkeypatch) as url:
        manager = MCPClientManager(url)
        assert len(await manager.discover()) == len(CONTRACTS)
        async with httpx.AsyncClient() as client:
            assert (await client.get(url.rsplit("/mcp", 1)[0] + "/health/ready")).status_code == 200
        queries = {
            "paper_search": {"query": "hybrid retrieval"},
            "search_chunks": {"query": "hybrid retrieval", "paper_id": paper.paper_id},
            "read_chunk": {"chunk_id": paper.paper_id + ":c0000"},
            "get_chunk_context": {"chunk_id": paper.paper_id + ":c0000"},
            "paper_read": {"paper_id": paper.paper_id}, "list_papers": {},
            "postgres_graph_query": {"paper_id": paper.paper_id},
            "external_paper_search": {"query": "Attention is all you need", "sources": ["arxiv"], "limit": 1},
        }
        for name, values in queries.items():
            output = await manager.execute(name, CONTRACTS[name].args(**values), context(identifier, name))
            assert output["operation_id"] == operation_id(identifier, identifier, name)
            if name not in {"list_papers", "external_paper_search"}:
                assert output["evidence"], name
            if name == "external_paper_search":
                assert output["papers"], f"External provider unavailable: {output['errors']}"
        args = relation_args(paper)
        await approve(identifier, args)
        result = await manager.execute("paper_relation_create", args, context(identifier, "write"))
        assert result["relation"]["source_id"] == paper.paper_id

async def test_live_authorization_expiry_cancel_and_hidden_tool(data, monkeypatch):
    identifier, paper = data
    async with running_server(monkeypatch) as url:
        manager = MCPClientManager(url)
        wrong_user = context(identifier)
        wrong_user.user_id = "other-user"
        with pytest.raises(ToolFailure):
            await manager.execute("list_papers", CONTRACTS["list_papers"].args(), wrong_user)
        async with session_scope() as session:
            (await session.get(Run, identifier)).input_json = {"goal": "analyse papers"}
        with pytest.raises(ToolFailure):
            await manager.execute("external_paper_search", CONTRACTS["external_paper_search"].args(query="test"), context(identifier))
        child = context("child", root_run_id=identifier, read_only_scope=True)
        child.user_id = identifier
        with pytest.raises(ToolFailure):
            await manager.execute("paper_relation_create", relation_args(paper), child)
        args = relation_args(paper)
        await approve(identifier, args)
        async with session_scope() as session:
            approval = await session.scalar(select(ToolApproval).where(
                ToolApproval.operation_id == operation_id(identifier, identifier, "write")))
            approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        with pytest.raises(ToolFailure) as error:
            await manager.execute("paper_relation_create", args, context(identifier, "write"))
        assert error.value.code == "approval_expired"
        async with session_scope() as session:
            (await session.get(Run, identifier)).status = "cancelled"
        with pytest.raises(ToolFailure):
            await manager.execute("list_papers", CONTRACTS["list_papers"].args(), context(identifier))

async def test_live_lost_response_restart_and_outage(data, monkeypatch):
    identifier, paper = data
    args = relation_args(paper)
    await approve(identifier, args)
    async with running_server(monkeypatch) as url:
        manager = MCPClientManager(url)
        original = manager.session
        calls = []
        @asynccontextmanager
        async def response_lost(*values):
            async with original(*values) as session:
                class LostResponse:
                    async def call_tool(self, *args, **kwargs):
                        calls.append(1)
                        await session.call_tool(*args, **kwargs)
                        raise ConnectionError("Injected response loss after committed call")
                yield LostResponse()
        manager.session = response_lost
        first = await manager.execute("paper_relation_create", args, context(identifier, "write"))
        assert len(calls) == 1
    # New Server instance, new connection pools; same persistent operation.
    async with running_server(monkeypatch) as restarted:
        result = await MCPClientManager(restarted).execute("paper_relation_create", args, context(identifier, "write"))
        assert result == first
    with pytest.raises(MCPUnavailable):
        await MCPClientManager(restarted).execute("list_papers", CONTRACTS["list_papers"].args(), context(identifier))
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(PaperRelation).where(
            PaperRelation.source_id == paper.paper_id)) == 1

async def test_live_model_run_and_postgres_checkpoints(data, monkeypatch):
    from app.agent.service import AgentService
    from app.agent.resources import AgentResources
    identifier, paper = data
    goal = f"阅读论文，仅调用 read_chunk 获取 {paper.paper_id}:c0000，然后用一条 claim 和对应 citation 总结实验内容。"
    async with session_scope() as session:
        run = await session.get(Run, identifier)
        run.status = "queued"
        run.input_json = {"goal": goal}
    async with running_server(monkeypatch) as url:
        monkeypatch.setattr(settings, "mcp_internal_url", url)
        service = AgentService()
        service.resources = AgentResources()
        try:
            await service.initialize()
            assert service.resources.backend == "postgres"
            result = await asyncio.wait_for(service.run_manager.execute(identifier), 180)
            assert result["evidence"] and result["receipts"]
            assert any(receipt["tool_name"] == "read_chunk" and receipt["status"] == "ok" for receipt in result["receipts"])
            async with session_scope() as session:
                assert (await session.get(Run, identifier)).status == "completed"
                assert await session.scalar(select(func.count()).select_from(ToolOperation).where(ToolOperation.run_id == identifier)) >= 1
                assert await session.scalar(select(func.count()).select_from(Event).where(Event.run_id == identifier)) >= 1
        finally:
            await service.close()

async def test_live_redis_roundtrip_and_sse_reconnect_ownership(data):
    from app.services.redis_streams import publish, consume, redis_client
    from app.agent.runtime.run_manager import DatabaseEventSink
    from app.auth import issue_session
    from app.main import app
    identifier, _ = data
    stream = "mcp_acceptance_" + identifier
    stop = asyncio.Event()
    received = []
    async def handler(payload):
        received.append(payload)
        stop.set()
    consumer = asyncio.create_task(consume(stream=stream, group=stream, consumer="acceptance",
                                          handler=handler, stop_event=stop, block_ms=200))
    try:
        await publish(stream, {"run_id": identifier})
        await asyncio.wait_for(consumer, 5)
        assert received == [{"run_id": identifier}]
    finally:
        if not consumer.done():
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
        client = redis_client()
        await client.delete(stream)
        await client.aclose()
    other = str(uuid4())
    async with session_scope() as session:
        session.add(User(id=other))
        await session.flush()
        # Synthetic terminal Run used only for SSE isolation; keep its queue
        # fields consistent with the current schema, without executing it.
        session.add(Run(id=other, user_id=identifier, thread_id=identifier,
                        queue_sequence=2, status="completed", delivery_status="delivered"))
        (await session.get(Thread, identifier)).next_run_sequence = 3
        run = await session.get(Run, identifier)
        run.status, run.delivery_status = "completed", "delivered"
        owner_token = await issue_session(session, user_id=identifier)
        other_token = await issue_session(session, user_id=other)
    await asyncio.gather(DatabaseEventSink(identifier).emit("acceptance.first", {}),
                         DatabaseEventSink(other).emit("acceptance.other", {}))
    async with session_scope() as session:
        resume_seq = await session.scalar(select(Event.seq).where(
            Event.run_id == identifier, Event.type == "acceptance.first"))
    assert resume_seq is not None
    await DatabaseEventSink(identifier).emit("acceptance.second", {})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://acceptance") as client:
        client.cookies.set(settings.auth_cookie_name, owner_token)
        path = f"/api/v2/runs/{identifier}/events/stream"
        response = await asyncio.wait_for(client.get(path, params={"after_seq": resume_seq}), 10)
        assert response.status_code == 200
        assert "acceptance.second" in response.text and "run.terminal" in response.text
        assert "acceptance.first" not in response.text and "acceptance.other" not in response.text
        client.cookies.set(settings.auth_cookie_name, other_token)
        assert (await asyncio.wait_for(client.get(path), 10)).status_code == 404
