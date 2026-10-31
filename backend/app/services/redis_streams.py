"""Redis Streams helpers used by ingestion and Agent workers."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings

logger = logging.getLogger(__name__)


def redis_client() -> Redis:
    return Redis.from_url(settings.redis_url, decode_responses=True)


async def publish(stream: str, payload: dict[str, Any]) -> str:
    """Publish one JSON payload to a Redis stream."""
    client = redis_client()
    try:
        message_id = await client.xadd(
            stream,
            {"payload": json.dumps(payload, ensure_ascii=False)},
        )
        return str(message_id)
    finally:
        await client.aclose()


async def consume(
    *,
    stream: str,
    group: str,
    consumer: str,
    handler: Callable[[dict[str, Any]], Awaitable[None]],
    stop_event: asyncio.Event,
    batch_size: int = 1,
    block_ms: int = 1000,
) -> None:
    """Consume a Redis stream until the supplied stop event is set."""
    client = redis_client()
    initialized = False
    failures = 0
    try:
        while not stop_event.is_set():
            try:
                if not initialized:
                    try:
                        await client.xgroup_create(stream, group, id="0", mkstream=True)
                    except RedisError as exc:
                        if "BUSYGROUP" not in str(exc):
                            raise
                    initialized = True
                response = await client.xreadgroup(group, consumer, streams={stream: ">"},
                    count=batch_size, block=block_ms)
                failures = 0
            except RedisError:
                initialized = False
                failures = min(failures + 1, 5)
                logger.warning("Stream consumer reconnecting stream=%s", stream)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=max(.05,
                        random.uniform(0, min(5, .25 * 2 ** (failures - 1)))))
                except TimeoutError:
                    pass
                continue
            if not response:
                continue
            for _, entries in response:
                for message_id, fields in entries:
                    try:
                        payload = json.loads(fields.get("payload", "{}"))
                        if not isinstance(payload, dict):
                            raise ValueError("stream payload must be an object")
                        await handler(payload)
                    except Exception:
                        logger.exception(
                            "stream handler failed stream=%s message_id=%s",
                            stream,
                            message_id,
                        )
                    finally:
                        try:
                            await client.xack(stream, group, message_id)
                        except RedisError:
                            # The Agent SQL queue remains authoritative; its delivery
                            # loop republishes queued Runs after Redis reconnects.
                            initialized = False
                            logger.warning("Stream acknowledgement unavailable stream=%s", stream)
    finally:
        await client.aclose()

