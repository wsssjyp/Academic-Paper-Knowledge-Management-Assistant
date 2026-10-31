"""Opt-in real services; only dedicated test URLs and per-test owned keys/schema."""
import asyncio
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.config import settings
from app.reliability.errors import ReliabilityError
from app.reliability.guards import ServiceProtection


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get("TEST_RELIABILITY_REDIS_URL"), reason="Dedicated Redis URL not configured")
async def test_two_instances_share_bucket_and_half_open_probe(monkeypatch):
    client = Redis.from_url(os.environ["TEST_RELIABILITY_REDIS_URL"], decode_responses=True)
    prefix = "test:reliability:" + uuid4().hex + ":"
    first, second = ServiceProtection(client, prefix=prefix), ServiceProtection(client, prefix=prefix)
    monkeypatch.setattr(settings, "service_protection_enabled", True)
    monkeypatch.setattr(settings, "service_protection_limits", {"quota": (.0001, 2), "fault": (1000, 1000)})
    monkeypatch.setattr(settings, "service_circuit_threshold", 2)
    monkeypatch.setattr(settings, "service_circuit_cooldown_seconds", .05)
    entered = 0
    async def request(guard):
        nonlocal entered
        try:
            async with guard.protect("quota", circuit=False):
                entered += 1
        except ReliabilityError as exc:
            assert exc.code == "rate_limited"
    try:
        await asyncio.gather(*(request(first if i % 2 else second) for i in range(20)))
        assert entered == 2
        for guard in (first, second):
            with pytest.raises(ConnectionError):
                async with guard.protect("fault"):
                    raise ConnectionError()
        with pytest.raises(ReliabilityError) as error:
            async with first.protect("fault"):
                pytest.fail("Open circuit executed business")
        assert error.value.code == "circuit_open"
        await asyncio.sleep(.07)
        probing, finish = asyncio.Event(), asyncio.Event()
        async def probe():
            async with first.protect("fault"):
                probing.set()
                await finish.wait()
        task = asyncio.create_task(probe())
        try:
            await asyncio.wait_for(probing.wait(), 2)
            with pytest.raises(ReliabilityError) as conflict:
                async with second.protect("fault"):
                    pytest.fail("Concurrent half-open probe")
            assert conflict.value.code == "circuit_open"
        finally:
            finish.set()
            await task
        async with second.protect("fault"):
            pass
        # Business/permission errors must not trip the circuit.
        for _ in range(3):
            with pytest.raises(PermissionError):
                async with first.protect("fault"):
                    raise PermissionError()
        async with second.protect("fault"):
            pass
    finally:
        keys = [key async for key in client.scan_iter(match=prefix + "*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


from test_mcp_postgres import database, ARGS


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get("TEST_MCP_POSTGRES_URL"), reason="Dedicated Postgres URL not configured")
@pytest.mark.parametrize("new_run", [False, True])
async def test_unknown_write_blocks_changed_call_and_reason(database, new_run):
    from sqlalchemy import select
    from app.models.orm import ToolOperation
    from app.repositories.tool_operations import prepare_approval, has_uncertain_writes
    from app.mcp_tools.contracts import ToolFailure
    await prepare_approval("r", "r", "original", "paper_relation_create", ARGS)
    async with database() as session:
        operation = await session.scalar(select(ToolOperation))
        operation.status = "unknown"
        identifier = operation.id
    root_id = "r"
    if new_run:
        from app.models.orm import Thread, Run
        from app.agent.state.lifecycle import initialize_run, transition_run
        from app.agent.state.definitions import RunEvent
        root_id = "r2"
        async with database() as session:
            thread = Thread(id="t2", user_id="u", next_run_sequence=2)
            session.add(thread)
            await session.flush()
            run = Run(id=root_id, user_id="u", thread_id="t2", queue_sequence=1,
                lifecycle_revision=0, mode="complex", input_json={"goal": "create relation"})
            session.add(run)
            await initialize_run(session, thread, run)
            await transition_run(session, root_id, RunEvent.CLAIM)
    with pytest.raises(ToolFailure) as failure:
        await prepare_approval(root_id, root_id, "changed", "paper_relation_create", {**ARGS, "reason": "changed explanation"})
    assert failure.value.code == "unknown_result"
    assert failure.value.detail.operation_id == identifier
    async with database() as session:
        assert await has_uncertain_writes(session, "r")


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get("TEST_MCP_POSTGRES_URL"), reason="Dedicated Postgres URL not configured")
async def test_public_operation_status_checks_owner_and_excludes_arguments(database):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api.runs import list_tool_operations, tool_metrics, get_tool_operation
    from app.repositories.tool_operations import prepare_approval
    from app.repositories.events import event_repository
    await prepare_approval("r", "r", "c", "paper_relation_create", ARGS)
    async with database() as session:
        with pytest.raises(HTTPException) as denied:
            await list_tool_operations("r", session, SimpleNamespace(id="other"))
        assert denied.value.status_code == 404
        rows = await list_tool_operations("r", session, SimpleNamespace(id="u"))
        assert len(rows) == 1 and "arguments" not in rows[0]
        with pytest.raises(HTTPException):
            await get_tool_operation(rows[0]["id"], session, SimpleNamespace(id="other"))
        assert (await get_tool_operation(rows[0]["id"], session, SimpleNamespace(id="u")))["status"] == "pending"
        await event_repository.append(session, "r", "tool.retry", {"error_detail": {"code": "timeout"}})
        await event_repository.append(session, "r", "tool.attempt", {"attempt": 2})
        metrics = await tool_metrics("r", session, SimpleNamespace(id="u"))
        assert metrics["retries"] == 1 and metrics["transport_attempts"] == 1
        assert metrics["error_codes"] == {"timeout": 1}


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get("TEST_MCP_POSTGRES_URL"), reason="Dedicated Postgres URL not configured")
@pytest.mark.parametrize("point,exit_code,effects", [("after_claim", 71, 0),
    ("before_commit", 72, 0), ("after_commit", 73, 1)])
async def test_hard_process_death_never_replays_uncertain_write(database, point, exit_code, effects):
    import sys
    from pathlib import Path
    from sqlalchemy import select, func
    from app.models.orm import APP_SCHEMA, ToolOperation, PaperRelation
    from app.mcp_tools import server
    from app.mcp_tools.contracts import ToolFailure
    from test_mcp_postgres import approve, CLAIMS, meta
    await approve(database)
    async with database() as session:
        schema = session.bind.sync_engine.get_execution_options()["schema_translate_map"][APP_SCHEMA]
    process = await asyncio.create_subprocess_exec(sys.executable,
        str(Path(__file__).parent / "fixtures" / "reliability_write_crash.py"), schema, point,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    assert process.returncode == exit_code, stderr.decode(errors="replace")[-2000:]
    if effects:
        recovered = await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta())
        assert recovered["relation"]["id"]
    else:
        with pytest.raises(ToolFailure) as error:
            await server.execute_tool("paper_relation_create", ARGS, CLAIMS, meta())
        assert error.value.code == "unknown_result"
    async with database() as session:
        assert await session.scalar(select(func.count()).select_from(PaperRelation)) == effects
        operation = await session.scalar(select(ToolOperation))
        assert operation.status == ("succeeded" if effects else "executing")
