"""Best-effort Redis wakeups; PostgreSQL owns all Run events and status."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import contextmanager
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings

_PENDING = "run_event_wakeups"


class RunEventWakeups:
    def __init__(self, url: str, channel: str) -> None:
        self.url = url
        self.channel = channel
        self._source = ""
        self.ready = asyncio.Event()
        self._watchers: dict[str, set[asyncio.Event]] = defaultdict(set)
        self._queue: asyncio.Queue[str] | None = None
        self._tasks: tuple[asyncio.Task, ...] = ()

    @property
    def running(self) -> bool:
        return bool(self._tasks)

    def start(self) -> None:
        if self.running:
            return
        self._source = uuid4().hex
        self.ready = asyncio.Event()
        self._queue = asyncio.Queue(maxsize=1024)
        self._tasks = (asyncio.create_task(self._listen()), asyncio.create_task(self._publish(self._queue)))

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, ()
        self._queue = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._set_ready(False)

    @contextmanager
    def watch(self, run_id: str):
        changed = asyncio.Event()
        self._watchers[run_id].add(changed)
        try:
            yield changed
        finally:
            self._watchers[run_id].remove(changed)
            if not self._watchers[run_id]:
                del self._watchers[run_id]

    def _wake(self, run_id: str) -> None:
        for changed in self._watchers.get(run_id, ()):
            changed.set()

    def committed(self, run_id: str) -> None:
        self._wake(run_id)
        if self._queue is not None:
            try:
                self._queue.put_nowait(run_id)
            except asyncio.QueueFull:
                pass  # Reconciliation covers a dropped hint.

    def _set_ready(self, ready: bool) -> None:
        if ready == self.ready.is_set():
            return
        (self.ready.set if ready else self.ready.clear)()
        # Reconcile changes committed around a disconnect or subscription setup.
        for run_id in self._watchers:
            self._wake(run_id)

    def _client(self) -> Redis:
        return Redis.from_url(self.url, decode_responses=True, socket_connect_timeout=0.5)

    async def _listen(self) -> None:
        async with self._client() as client:
            while True:
                try:
                    async with client.pubsub() as subscriber:
                        async with asyncio.timeout(1.0):
                            await subscriber.subscribe(self.channel)
                            ack = await subscriber.get_message(timeout=1.0)
                            if not ack or ack["type"] != "subscribe":
                                raise TimeoutError
                        self._set_ready(True)
                        while True:
                            message = await subscriber.get_message(timeout=1.0)
                            if message and message["type"] == "message":
                                source, _, run_id = message["data"].partition(":")
                                if run_id and source != self._source:
                                    self._wake(run_id)
                            elif message and message["type"] == "subscribe":
                                # redis-py can re-subscribe on a reconnected socket.
                                self._set_ready(False)
                                self._set_ready(True)
                except (RedisError, OSError, TimeoutError):
                    self._set_ready(False)
                    await asyncio.sleep(1.0)

    async def _publish(self, queue: asyncio.Queue[str]) -> None:
        async with self._client() as client:
            while True:
                batch = {await queue.get()}
                for _ in range(63):
                    try:
                        batch.add(queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                try:
                    async with asyncio.timeout(0.5):
                        async with client.pipeline(transaction=False) as pipeline:
                            for run_id in batch:
                                pipeline.publish(self.channel, f"{self._source}:{run_id}")
                            await pipeline.execute()
                except (RedisError, OSError, TimeoutError):
                    pass  # Hints are disposable and never delay the commit.


run_event_wakeups = RunEventWakeups(settings.redis_url, f"{settings.agent_run_stream}:events:wakeup:v1")


def wake_run_after_commit(session: AsyncSession, run_id: str) -> None:
    if run_event_wakeups.running:
        session.info.setdefault(_PENDING, set()).add(run_id)


@event.listens_for(Session, "after_commit")
def _wake_committed_runs(session: Session) -> None:
    if not session.in_nested_transaction():
        for run_id in session.info.pop(_PENDING, ()):
            run_event_wakeups.committed(run_id)


@event.listens_for(Session, "after_rollback")
def _discard_rolled_back_wakeups(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info.pop(_PENDING, None)
