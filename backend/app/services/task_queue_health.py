"""Read-only queue probes and durable dispatch gauges, without task payloads."""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import func, select

from app.config import settings
from app.db import session_scope
from app.models.orm import utcnow
from app.models.task_dispatch import TaskDispatch
from app.services.task_dispatch import FALLBACK_QUEUE, ROUTES, TASK_KINDS, validate_kinds

logger = logging.getLogger(__name__)


async def outbox_snapshot(kinds):
    kinds = validate_kinds(kinds)
    now = utcnow()
    selected = (*kinds, *(f"dead-{kind}" for kind in kinds))
    async with asyncio.timeout(settings.task_queue_health_timeout_seconds), session_scope() as session:
        rows = (await session.execute(select(
            TaskDispatch.kind, func.count(), func.min(TaskDispatch.created_at),
            func.count().filter(TaskDispatch.failures > 0),
            func.count().filter(TaskDispatch.routing_blocked.is_(True)),
        ).where(TaskDispatch.consumed_at.is_(None), TaskDispatch.kind.in_(selected))
            .group_by(TaskDispatch.kind))).all()
    return {kind: {
        "pending": count,
        "oldest_pending_at": oldest.isoformat() if oldest else None,
        "oldest_pending_seconds": max(0, int((now - oldest).total_seconds())) if oldest else 0,
        "publish_failures_pending": failures,
        "routing_blocked": blocked,
    } for kind, count, oldest, failures, blocked in rows}


async def broker_snapshot(kinds):
    """Passive declarations only: a probe must never create/rebind/purge queues."""
    import aio_pika

    routes = [route for route in ROUTES.values()
              if route.kind in kinds]
    if not settings.rabbitmq_url:
        return {"status": "unavailable", "queues": {}, "issues": ["rabbitmq_not_configured"]}
    connection = None
    queues, issues, alerts = {}, [], []
    names = {route.queue: "work" for route in routes}
    names.update({route.dead: "dead" for route in routes})
    names[FALLBACK_QUEUE] = "unrouted"
    try:
        async with asyncio.timeout(settings.task_queue_health_timeout_seconds):
            connection = await aio_pika.connect(settings.rabbitmq_url, timeout=1)
            for name, role in names.items():
                # A failed passive declaration closes its channel. Isolate probes.
                try:
                    async with connection.channel(publisher_confirms=False) as channel:
                        queue = await channel.declare_queue(name, passive=True)
                        result = queue.declaration_result
                        queues[name] = {"role": role, "ready": result.message_count,
                                        "consumers": result.consumer_count}
                        if role == "work" and not result.consumer_count:
                            issues.append(f"no_consumers:{name}")
                        if role != "work" and result.message_count:
                            alerts.append(f"{role}_messages:{name}")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    queues[name] = {"role": role, "error": type(exc).__name__}
                    issues.append(f"queue_unavailable:{name}")
    except Exception as exc:
        issues.append(f"broker_unavailable:{type(exc).__name__}")
    finally:
        if connection is not None:
            try:
                async with asyncio.timeout(1):
                    await connection.close()
            except Exception:
                pass
    return {"status": "degraded" if issues else "ok", "queues": queues,
            "issues": issues, "alerts": alerts}


async def snapshot(*, kinds=None):
    if kinds is None:
        kinds = tuple(kind for kind in TASK_KINDS if kind != "paper_graph" or settings.graph_projection_enabled)
    kinds = validate_kinds(kinds)
    broker, outbox = await asyncio.gather(broker_snapshot(kinds), outbox_snapshot(kinds),
                                         return_exceptions=True)
    issues = []
    if isinstance(broker, Exception):
        broker = {"status": "unavailable", "queues": {}, "issues": ["broker_probe_failed"]}
    issues.extend(broker["issues"])
    if isinstance(outbox, Exception):
        outbox = {}
        issues.append("outbox_probe_failed")
    for kind, values in outbox.items():
        if values["routing_blocked"]:
            issues.append(f"routing_blocked:{kind}")
        if values["publish_failures_pending"]:
            issues.append(f"publish_failures:{kind}")
    # Age is exposed for alerting, but does not fail readiness: conversation
    # ordering and scheduled retries can legitimately keep an intent pending.
    aged = [kind for kind, values in outbox.items()
            if values["oldest_pending_seconds"] >= settings.task_queue_backlog_warning_seconds]
    return {"status": "degraded" if issues else "ok",
            "transports": {kind: "rabbitmq" for kind in kinds},
            "broker": broker, "outbox": outbox, "issues": issues,
            "alerts": broker.get("alerts", []),
            "aged_pending_kinds": aged}


async def emit_snapshot(*, kinds):
    values = await snapshot(kinds=kinds)
    emit = logger.warning if values["issues"] or values["alerts"] or values["aged_pending_kinds"] else logger.info
    emit("task_queue_snapshot %s", json.dumps(values, sort_keys=True))
    return values
