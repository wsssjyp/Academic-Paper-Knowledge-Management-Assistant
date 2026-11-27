"""AMQP integration against a dedicated, disposable RabbitMQ vhost."""
import asyncio
import json
import os
from uuid import uuid4
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services.task_dispatch import Broker, PAPER, PAPER_PARSE, RUN, COMPILE, CONTEXT, decode, run_route


async def get_delivery(queue):
    # AMQP basic.get is non-blocking; its timeout bounds the RPC, not arrival.
    async with asyncio.timeout(5):
        while (message := await queue.get(fail=False)) is None:
            await asyncio.sleep(.05)
    return message




@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("route", [PAPER, PAPER_PARSE, RUN, COMPILE, CONTEXT])
async def test_confirm_redeliver_and_dead_letter(monkeypatch, route):
    url = os.environ.get("TEST_TASK_RABBITMQ_URL")
    if not url:
        pytest.skip("Set TEST_TASK_RABBITMQ_URL to a dedicated empty RabbitMQ vhost")
    monkeypatch.setattr(settings, "rabbitmq_url", url)
    broker = Broker()
    payload = {"v": 1, "kind": route.kind, "dispatch_id": str(uuid4())}
    try:
        channel = await broker.channel()
        _, queue = await broker.topology(channel, route)
        assert queue.declaration_result.message_count == 0, "Integration vhost must be empty"
        await broker.publish(route, payload)
        message = await get_delivery(queue)
        assert decode(route.kind, json.loads(message.body)) == payload["dispatch_id"]
        await channel.close()  # Leave delivery unacknowledged.
        channel = await broker.channel()
        _, queue = await broker.topology(channel, route)
        async with asyncio.timeout(5):
            while (message := await queue.get(fail=False)) is None:
                await asyncio.sleep(.05)
        assert message.redelivered
        await message.reject(requeue=False)
        dead = await channel.get_queue(route.dead)
        async with asyncio.timeout(5):
            while (message := await dead.get(fail=False)) is None:
                await asyncio.sleep(.05)
        assert json.loads(message.body) == payload
        await message.ack()
    finally:
        await broker.close()


@pytest.mark.parametrize(("kind", "execution_kind", "route"), [
    ("async", None, RUN),
    ("async", "workspace_compile", RUN),
    ("compile", "workspace_compile", COMPILE),
    ("context", "context_compact", CONTEXT),
])
def test_route_uses_authoritative_run_execution_branch(kind, execution_kind, route):
    assert run_route(SimpleNamespace(kind=kind, input_json={"execution_kind": execution_kind})) is route


@pytest.mark.integration
@pytest.mark.asyncio
async def test_topic_routes_only_to_matching_queue_and_unmatched_goes_to_fallback(monkeypatch):
    url = os.environ.get("TEST_TASK_RABBITMQ_URL")
    if not url:
        pytest.skip("Set TEST_TASK_RABBITMQ_URL to a dedicated empty RabbitMQ vhost")
    import aio_pika
    monkeypatch.setattr(settings, "rabbitmq_url", url)
    broker = Broker()
    try:
        channel = await broker.channel()
        queues = {}
        for route in (PAPER, PAPER_PARSE, RUN, COMPILE, CONTEXT):
            exchange, queues[route] = await broker.topology(channel, route)
        fallback = await broker.fallback(channel)
        for route in queues:
            payload = {"v": 1, "kind": route.kind, "dispatch_id": str(uuid4())}
            await broker.publish(route, payload)
            message = await get_delivery(queues[route])
            assert json.loads(message.body) == payload
            await message.ack()
            assert await fallback.get(fail=False) is None
            for other, queue in queues.items():
                if other != route:
                    assert await queue.get(fail=False) is None
        await exchange.publish(aio_pika.Message(b"{}"), routing_key="image.process.normal", mandatory=True)
        message = await get_delivery(fallback)
        assert message.routing_key == "image.process.normal"
        await message.ack()
        for queue in queues.values():
            assert await queue.get(fail=False) is None
        dead_queues = {route: await channel.get_queue(route.dead) for route in queues}
        for route in queues:
            diagnostic = {
                "v": 1, "kind": route.kind, "dispatch_id": str(uuid4()),
                "target_id": str(uuid4()), "stage": "test", "error_code": "simulated",
            }
            await broker.publish(route, diagnostic, diagnostic=True)
            message = await get_delivery(dead_queues[route])
            assert json.loads(message.body) == diagnostic
            await message.ack()
            for other, queue in dead_queues.items():
                if other != route:
                    assert await queue.get(fail=False) is None
    finally:
        await broker.close()
