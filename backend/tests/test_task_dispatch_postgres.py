"""Real PostgreSQL ownership, retry and cutover checks in UUID-owned schemas.

Broker publication is injected except in the explicitly gated combined test.
Never point these fixtures at an application database or broker vhost.
"""
import os
import asyncio
import json
import subprocess
from datetime import timedelta
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from test_phase21_postgres import database, seed
from app.config import settings
from app.models.orm import Upload, User, utcnow
from app.models.task_dispatch import IngestionJob, TaskDispatch
from app.services import task_dispatch as dispatch, task_queue_health
from app.maintenance import task_dispatch as maintenance

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE21_POSTGRES_TEST_URL"), reason="Isolated PostgreSQL 16 URL required")]


@pytest_asyncio.fixture
async def queue_db(database, monkeypatch):
    monkeypatch.setattr(dispatch, "session_scope", database.scope)
    monkeypatch.setattr(task_queue_health, "session_scope", database.scope)
    monkeypatch.setattr(maintenance, "session_scope", database.scope)
    monkeypatch.setattr(dispatch.broker, "publish", AsyncMock())
    return database


async def add_papers(db):
    async with db.scope() as session:
        session.add(User(id="paper-owner"))
        await session.flush()
        uploads = [Upload(id=str(uuid4()), user_id="paper-owner", filename="test.pdf", file_path="unused")
                   for _ in range(2)]
        session.add_all(uploads)
        await session.flush()
        future = utcnow() + timedelta(hours=1)
        for kind, upload in zip(dispatch.PAPER_KINDS, uploads):
            session.add(IngestionJob(upload_id=upload.id, next_at=future))
            await dispatch.schedule(session, kind, upload.id)
    return future


@pytest.mark.asyncio
async def test_publishers_do_not_claim_delay_or_clean_up_another_lane(queue_db):
    db = queue_db
    _, runs = await seed(db, count=2)
    await add_papers(db)
    async with db.scope() as session:
        before = {row.id: row.next_at for row in await session.scalars(select(TaskDispatch))}
    await dispatch.publish_due(kinds=dispatch.PAPER_KINDS)
    assert {call.args[0].kind for call in dispatch.broker.publish.await_args_list} == set(dispatch.PAPER_KINDS)
    async with db.scope() as session:
        for row in await session.scalars(select(TaskDispatch).where(TaskDispatch.kind == "run")):
            assert row.next_at == before[row.id] and row.consumed_at is None
    dispatch.broker.publish.reset_mock()
    await dispatch.publish_due(kinds=dispatch.RUN_KINDS)
    assert dispatch.broker.publish.await_count == 1  # Later entries in this thread remain queued.
    assert dispatch.broker.publish.await_args.args[0] is dispatch.RUN
    async with db.scope() as session:
        later = await session.scalar(select(TaskDispatch).where(TaskDispatch.target_id == runs[1]))
        assert later.next_at == before[later.id]


@pytest.mark.asyncio
async def test_broker_failure_retains_intent_and_retries_instead_of_marking_consumed(queue_db):
    db = queue_db
    await add_papers(db)
    dispatch.broker.publish.side_effect = ConnectionError("offline")
    await dispatch.publish_due(kinds=dispatch.PAPER_KINDS)
    async with db.scope() as session:
        rows = list(await session.scalars(select(TaskDispatch)))
        assert len(rows) == 2
        assert all(row.consumed_at is None and row.failures == 1 for row in rows)
        assert all(row.next_at < utcnow() + timedelta(seconds=120) for row in rows)
    report = await task_queue_health.outbox_snapshot(dispatch.PAPER_KINDS)
    assert all(values["publish_failures_pending"] == 1 for values in report.values())


@pytest.mark.asyncio
async def test_paper_rearm_covers_parse_and_ingestion_without_shortening_business_retry(queue_db):
    db = queue_db
    future = await add_papers(db)
    _, runs = await seed(db)
    async with db.scope() as session:
        for row in await session.scalars(select(TaskDispatch).where(TaskDispatch.kind.in_(dispatch.PAPER_KINDS))):
            row.routing_blocked, row.failures = True, 3
    report = await maintenance.main("paper", True)
    assert report["rearmed"] == 2
    async with db.scope() as session:
        for row in await session.scalars(select(TaskDispatch).where(TaskDispatch.kind.in_(dispatch.PAPER_KINDS))):
            assert not row.routing_blocked and row.failures == 0 and row.next_at == future
        assert (await session.scalar(select(TaskDispatch).where(TaskDispatch.target_id == runs[0]))).consumed_at is None


@pytest.mark.asyncio
async def test_inspection_is_read_only_and_includes_blocked_parse_dispatch(queue_db):
    db = queue_db
    await add_papers(db)
    async with db.scope() as session:
        row = await session.scalar(select(TaskDispatch).where(TaskDispatch.kind == "paper_parse"))
        row.routing_blocked, row.failures = True, 2
        original_next = row.next_at
    report = await maintenance.main("paper", False)
    assert report["outbox"]["paper_parse"]["routing_blocked"] == 1
    assert "rearmed" not in report
    async with db.scope() as session:
        row = await session.scalar(select(TaskDispatch).where(TaskDispatch.kind == "paper_parse"))
        assert row.routing_blocked and row.failures == 2 and row.next_at == original_next


@pytest.mark.asyncio
async def test_real_broker_outage_recovers_outbox_and_duplicate_delivery_is_consumed_once(queue_db, monkeypatch):
    required = ("TEST_TASK_RABBITMQ_URL", "TASK_TEST_RABBIT_CONTAINER", "TASK_TEST_CONTAINER_OWNER", "TASK_TEST_DOCKER")
    if not all(os.environ.get(key) for key in required):
        pytest.skip("Run the disposable queue acceptance script for the broker stop/start test")
    docker, container = os.environ["TASK_TEST_DOCKER"], os.environ["TASK_TEST_RABBIT_CONTAINER"]

    async def command(*args):
        return await asyncio.to_thread(subprocess.run, [docker, *args], check=True,
                                       capture_output=True, text=True, timeout=30)

    labels = json.loads((await command("inspect", container, "--format", "{{json .Config.Labels}}")).stdout)
    assert labels.get("paper-assistant.queue-test") == os.environ["TASK_TEST_CONTAINER_OWNER"]
    real_broker = dispatch.Broker()
    monkeypatch.setattr(dispatch, "broker", real_broker)
    monkeypatch.setattr(settings, "rabbitmq_url", os.environ["TEST_TASK_RABBITMQ_URL"])
    await add_papers(queue_db)
    try:
        # Stop the broker application, preserving the container's dynamically
        # assigned host port. Restarting the container can assign another port.
        await command("exec", container, "rabbitmqctl", "stop_app")
        try:
            await dispatch.publish_due(kinds=dispatch.PAPER_KINDS)
            async with queue_db.scope() as session:
                rows = list(await session.scalars(select(TaskDispatch)))
                assert all(row.failures == 1 and row.consumed_at is None for row in rows)
            probe = await task_queue_health.broker_snapshot(dispatch.PAPER_KINDS)
            assert probe["status"] == "degraded"
        finally:
            await command("exec", container, "rabbitmqctl", "start_app")
        async with asyncio.timeout(90):
            while True:
                try:
                    await command("exec", container, "rabbitmq-diagnostics", "-q", "check_port_connectivity")
                    break
                except subprocess.CalledProcessError:
                    await asyncio.sleep(1)
        async with queue_db.scope() as session:
            for row in await session.scalars(select(TaskDispatch)):
                row.next_at = utcnow()
        await dispatch.publish_due(kinds=dispatch.PAPER_KINDS)
        probe = await task_queue_health.broker_snapshot(dispatch.PAPER_KINDS)
        assert f"no_consumers:{dispatch.PAPER.queue}" in probe["issues"]
        assert probe["queues"][dispatch.PAPER.queue]["ready"] == 1
        channel = await real_broker.channel()
        _, parse_queue = await real_broker.topology(channel, dispatch.PAPER_PARSE)
        parsed = await parse_queue.get(timeout=5)
        assert dispatch.decode("paper_parse", json.loads(parsed.body))
        await parsed.ack()
        async with queue_db.scope() as session:
            intent = await session.scalar(select(TaskDispatch).where(TaskDispatch.kind == "paper"))
            payload = {"v": 1, "kind": "paper", "dispatch_id": intent.id}
        await real_broker.publish(dispatch.PAPER, payload)  # Duplicate notification of the same intent.
        stop, accepted, deliveries = asyncio.Event(), [], []

        async def handler(dispatch_id, acknowledge):
            async with queue_db.scope() as session:
                intent = await dispatch.consume_intent(session, "paper", dispatch_id)
                if intent:
                    intent.consumed_at = utcnow()
                    accepted.append(dispatch_id)
            await acknowledge()
            deliveries.append(dispatch_id)
            if len(deliveries) == 2:
                stop.set()

        await asyncio.wait_for(dispatch.consume("paper", handler, stop_event=stop,
                                               route=dispatch.PAPER), 15)
        assert accepted == [payload["dispatch_id"]]
        assert deliveries == [payload["dispatch_id"]] * 2
    finally:
        await real_broker.close()
