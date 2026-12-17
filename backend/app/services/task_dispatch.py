"""PostgreSQL outbox and RabbitMQ task delivery."""
import asyncio
import json
import logging
from datetime import timedelta
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import exists, select, text, update
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import session_scope
from app.models.orm import Run, Thread, utcnow
from app.models.task_dispatch import TaskDispatch

log = logging.getLogger(__name__)
EXCHANGE = "paper.tasks.v2"
DEAD_EXCHANGE = f"{EXCHANGE}.dead"
FALLBACK_EXCHANGE = f"{EXCHANGE}.unrouted"
FALLBACK_QUEUE = "agent.default.queue"


@dataclass(frozen=True)
class Route:
    kind: str
    key: str
    dead: str
    concurrency: int

    @property
    def queue(self):
        return f"{self.key}.queue"


PAPER = Route("paper", "paper.ingest.normal", "paper.ingest.dead.queue", 1)
PAPER_PARSE = Route("paper_parse", "paper.parse.normal", "paper.parse.dead.queue", 2)
GRAPH = Route("paper_graph", "paper.graph.low", "paper.graph.dead.queue", 1)
RUN = Route("run", "agent.run.normal", "agent.run.dead.queue", 6)
COMPILE = Route("run", "agent.compile.normal", "agent.compile.dead.queue", 1)
CONTEXT = Route("run", "agent.context.low", "agent.shared.dead.queue", 1)
RUN_ROUTES = (RUN, COMPILE, CONTEXT)
PAPER_ROUTES = {route.kind: route for route in (PAPER, PAPER_PARSE, GRAPH)}
ROUTES = {route.key: route for route in (*PAPER_ROUTES.values(), *RUN_ROUTES)}
PAPER_KINDS = ("paper", "paper_parse")
RUN_KINDS = ("run",)
TASK_KINDS = (*PAPER_ROUTES, *RUN_KINDS)


def validate_kinds(kinds):
    kinds = tuple(dict.fromkeys(kinds))
    if not kinds or set(kinds) - set(TASK_KINDS):
        raise ValueError("An explicit, non-empty task dispatch scope is required")
    return kinds


class InvalidRoute(ValueError):
    pass


def run_route(run):
    from app.agent.state.definitions import run_execution_branch
    if run_execution_branch(run) == "workspace_compile":
        return COMPILE
    return CONTEXT if run.kind == "context" else RUN


async def schedule_diagnostic(session, route, target_id, *, stage, error_code):
    await session.execute(insert(TaskDispatch).values(
        id=str(uuid4()), kind=f"dead-{route.kind}", target_id=target_id,
        diagnostic={"route": route.key, "stage": stage, "error_code": error_code},
    ).on_conflict_do_nothing(index_elements=["kind", "target_id"],
                            index_where=text("consumed_at IS NULL")))



async def schedule(session, kind, target_id, *, when=None, checkpoint_id=None, execution_attempts=0):
    if checkpoint_id is not None:
        await session.execute(update(TaskDispatch).where(
            TaskDispatch.kind == kind, TaskDispatch.target_id == target_id,
            TaskDispatch.consumed_at.is_(None),
            TaskDispatch.checkpoint_id.is_distinct_from(checkpoint_id),
        ).values(consumed_at=utcnow()))
    await session.execute(insert(TaskDispatch).values(
        id=str(uuid4()), kind=kind, target_id=target_id, next_at=when or utcnow(),
        checkpoint_id=checkpoint_id,
        execution_attempts=execution_attempts,
    ).on_conflict_do_nothing(index_elements=["kind", "target_id"],
                            index_where=text("consumed_at IS NULL")))


async def consume_intent(session, kind, dispatch_id, *, lock=True):
    stmt = select(TaskDispatch).where(TaskDispatch.id == dispatch_id,
                                     TaskDispatch.kind == kind,
                                     TaskDispatch.consumed_at.is_(None))
    return await session.scalar(stmt.with_for_update() if lock else stmt)


def decode(kind, payload):
    if not isinstance(payload, dict) or set(payload) != {"v", "kind", "dispatch_id"}:
        raise ValueError("invalid dispatch envelope")
    if type(payload["v"]) is not int or payload["v"] != 1 or payload["kind"] != kind:
        raise ValueError("unsupported dispatch envelope")
    value = payload["dispatch_id"]
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("invalid dispatch ID")
    return value


class Broker:
    def __init__(self):
        self.connection = None
        self.publisher = None
        self.lock = asyncio.Lock()

    async def channel(self, confirms=False):
        import aio_pika
        async with self.lock:
            if self.connection is None or self.connection.is_closed:
                self.connection = await aio_pika.connect_robust(settings.rabbitmq_url, timeout=5)
            return await self.connection.channel(
                publisher_confirms=confirms, on_return_raises=confirms)

    async def fallback(self, channel):
        alternate = await channel.declare_exchange(FALLBACK_EXCHANGE, "topic", durable=True)
        queue = await channel.declare_queue(FALLBACK_QUEUE, durable=True,
                                            arguments={"x-queue-type": "quorum"})
        await queue.bind(alternate, "#")
        return queue

    async def topology(self, channel, route):
        await self.fallback(channel)
        exchange = await channel.declare_exchange(EXCHANGE, "topic", durable=True,
                                                   arguments={"alternate-exchange": FALLBACK_EXCHANGE})
        dead = await channel.declare_exchange(DEAD_EXCHANGE, "direct", durable=True)
        dlq = await channel.declare_queue(route.dead, durable=True,
                                          arguments={"x-queue-type": "quorum"})
        await dlq.bind(dead, route.key)
        arguments = {
            "x-queue-type": "quorum", "x-dead-letter-exchange": DEAD_EXCHANGE,
            "x-dead-letter-routing-key": route.key,
            "x-delivery-limit": 5, "x-consumer-timeout": 7200000,
        }
        if route.kind in PAPER_ROUTES:
            arguments.update({"x-max-length": 32, "x-max-length-bytes": 1024 * 1024,
                              "x-overflow": "reject-publish"})
        queue = await channel.declare_queue(route.queue, durable=True, arguments=arguments)
        await queue.bind(exchange, route.key)
        return exchange, queue

    async def publish(self, route, payload, *, diagnostic=False):
        import aio_pika
        if self.publisher is None or self.publisher.is_closed:
            self.publisher = await self.channel(True)
        exchange, _ = await self.topology(self.publisher, route)
        if diagnostic:
            exchange = await self.publisher.get_exchange(DEAD_EXCHANGE, ensure=False)
        result = await exchange.publish(aio_pika.Message(
            json.dumps(payload).encode(), content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT, message_id=payload["dispatch_id"],
        ), routing_key=route.key, mandatory=True, timeout=5)
        from pamqp.commands import Basic
        if not isinstance(result, Basic.Ack):
            raise RuntimeError("broker did not confirm dispatch")

    async def close(self):
        if self.connection is not None:
            await self.connection.close()
        self.connection = self.publisher = None


broker = Broker()


async def publish_due(*, kinds):
    """Publish only the lanes owned by this process, including their diagnostics."""
    kinds = validate_kinds(kinds)
    now = utcnow()
    older = aliased(Run)# 为了避免与当前查询的Run表冲突，创建一个别名
    run_exists = exists(select(1).where(Run.id == TaskDispatch.target_id))
    eligible = exists(select(1).select_from(Run).join(Thread, Thread.id == Run.thread_id).where(
        Run.id == TaskDispatch.target_id,
        (Thread.active_run_id.is_(None) | (Thread.active_run_id == Run.id)),
        (((Run.status == "running") & TaskDispatch.checkpoint_id.is_not(None))
         | ((Run.status == "queued") & TaskDispatch.checkpoint_id.is_(None)
            & ~exists(select(1).where(older.thread_id == Run.thread_id, older.status == "queued",
                                     older.queue_sequence < Run.queue_sequence)))),
    ))
    diagnostic_kinds = [f"dead-{kind}" for kind in kinds]
    async with session_scope() as session:
        if "run" in kinds:
            await session.execute(update(TaskDispatch).where(
                TaskDispatch.kind == "run", TaskDispatch.consumed_at.is_(None),
                (~run_exists | exists(select(1).where(Run.id == TaskDispatch.target_id,
                    ~Run.status.in_(("queued", "running"))))),
            ).values(consumed_at=now))
        rows = list((await session.scalars(select(TaskDispatch).where(
            TaskDispatch.consumed_at.is_(None), TaskDispatch.next_at <= now,
            TaskDispatch.routing_blocked.is_(False),
            TaskDispatch.kind.in_((*kinds, *diagnostic_kinds)),
            (TaskDispatch.kind.in_(tuple(PAPER_ROUTES)) | ((TaskDispatch.kind == "run") & eligible)
             | TaskDispatch.kind.in_(diagnostic_kinds)),
        ).order_by(TaskDispatch.next_at).limit(20).with_for_update(skip_locked=True))).all())
        run_ids = {row.target_id for row in rows if row.kind == "run"}
        run_routes = {run.id: run_route(run) for run in (await session.scalars(
            select(Run).where(Run.id.in_(run_ids)))).all()} if run_ids else {}
        for row in rows:
            row.next_at = now + timedelta(seconds=120)
    for row in rows:
        payload = {"v": 1, "kind": row.kind, "dispatch_id": row.id}
        failures = row.failures
        diagnostic = row.kind in diagnostic_kinds
        delivered = False
        try:
            if diagnostic:
                data = row.diagnostic
                route = ROUTES[data["route"]]
                await broker.publish(route, {
                    "v": 1, "kind": route.kind, "dispatch_id": row.id,
                    "target_id": row.target_id, "stage": data["stage"], "error_code": data["error_code"],
                }, diagnostic=True)
                delivered = True
            else:
                route = PAPER_ROUTES.get(row.kind) or run_routes[row.target_id]
                await broker.publish(route, payload)
            delay, failures = 900, 0
        except Exception:
            log.warning("task_dispatch_publish_failed kind=%s dispatch_id=%s", row.kind, row.id)
            failures += 1
            delay = min(120, 2 ** min(failures, 7))
        async with session_scope() as session:
            values = {"next_at": utcnow() + timedelta(seconds=delay), "failures": failures}
            if delivered:
                values["consumed_at"] = utcnow()
            await session.execute(update(TaskDispatch).where(
                TaskDispatch.id == row.id, TaskDispatch.consumed_at.is_(None),
                TaskDispatch.next_at == row.next_at, TaskDispatch.routing_blocked.is_(False),
            ).values(**values))


async def consume(kind, handler, *, stop_event, route):
    if route is None or route.kind != kind:
        raise ValueError("RabbitMQ consumers require a route for their task kind")
    concurrency = route.concurrency
    while not stop_event.is_set():
        channel = None
        active = set()
        slots = asyncio.Semaphore(concurrency)
        try:
            channel = await broker.channel()
            await channel.set_qos(prefetch_count=concurrency)
            _, queue = await broker.topology(channel, route)
            async def deliver(message):
                task = asyncio.current_task()
                active.add(task)
                try:
                    async with slots:
                        await handle_message(message)
                finally:
                    active.discard(task)

            async def handle_message(message):
                try:
                    if message.routing_key != route.key:
                        raise InvalidRoute("routing key does not match queue")
                    dispatch_id = decode(kind, json.loads(message.body))
                except (ValueError, UnicodeError):
                    await message.reject(requeue=False)
                    return
                try:
                    if kind == "run":
                        await handler(dispatch_id, message.ack, expected_route=route.key)
                    else:
                        await handler(dispatch_id, message.ack)
                    if not message.processed:
                        await message.ack()
                except InvalidRoute:
                    await message.reject(requeue=False)
                except Exception:
                    log.exception("task_dispatch_consume_failed kind=%s dispatch_id=%s", kind, dispatch_id)
                    if not message.processed:
                        await asyncio.sleep(2)
                        await message.reject(requeue=True)
            tag = await queue.consume(deliver)
            try:
                await stop_event.wait()
            finally:
                await queue.cancel(tag)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("task_dispatch_consumer_reconnect kind=%s", kind, exc_info=True)
            await asyncio.sleep(2)
        finally:
            callbacks = list(active)
            for callback in callbacks:
                callback.cancel()
            if callbacks:
                await asyncio.gather(*callbacks, return_exceptions=True)
            if channel is not None and not channel.is_closed:
                await channel.close()

async def consume_unrouted(stop_event):
    """Quarantine the dispatch without consuming its SQL execution intent."""
    while not stop_event.is_set():
        channel = None
        try:
            channel = await broker.channel()
            queue = await broker.fallback(channel)
            while not stop_event.is_set():
                message = await queue.get(fail=False, timeout=5)
                if message is None:
                    await asyncio.sleep(2)
                    continue
                try:
                    payload = json.loads(message.body)
                    kind = payload.get("kind") if isinstance(payload, dict) else None
                    if kind not in TASK_KINDS:
                        raise ValueError("unknown kind")
                    dispatch_id = decode(kind, payload)
                except (ValueError, UnicodeError):
                    log.warning("task_dispatch_unrouted_invalid message_id=%r", message.message_id)
                    await message.ack()
                    continue
                async with session_scope() as session:
                    row = await consume_intent(session, kind, dispatch_id)
                    if row:
                        row.routing_blocked = True
                log.error("task_dispatch_unrouted kind=%s dispatch_id=%s key=%r",
                          kind, dispatch_id, message.routing_key)
                await message.ack()
        except Exception:
            log.exception("task dispatch quarantine unavailable")
            await asyncio.sleep(2)
        finally:
            if channel is not None and not channel.is_closed:
                await channel.close()
