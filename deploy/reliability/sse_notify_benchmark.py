"""Measure SSE wakeups against the polling implementation on disposable services."""
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import types
from contextvars import ContextVar
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

os.environ["POSTGRES_URL"] = os.environ["SSE_PROBE_DSN"]
os.environ["POSTGRES_SCHEMA"] = "sse_notify_" + uuid4().hex[:12]
os.environ["LANGGRAPH_SCHEMA"] = os.environ["POSTGRES_SCHEMA"] + "_graph"
os.environ["REDIS_URL"] = os.environ["SSE_PROBE_REDIS_URL"]
os.environ["ALLOW_ANONYMOUS_DEFAULT_USER"] = "false"

from app import auth, db
from app.api import runs
from app.models.orm import Run, Thread
from app.repositories.auth import auth_repository
from app.repositories.events import event_repository
from app.services import run_event_wakeups as wakeups

TOKEN = uuid4().hex
SSE = ContextVar("sse", default=False)


def p95(values):
    return round(statistics.quantiles(values, n=20, method="inclusive")[-1], 2) if len(values) > 1 else (
        round(values[0], 2) if values else None
    )


class RedisLink:
    """Cut only the API subscriber's connection; the writer still uses real Redis."""

    def __init__(self, url):
        self.redis = urlsplit(url)
        self.online = True
        self.writers = set()

    async def pipe(self, reader, writer):
        while data := await reader.read(8192):
            writer.write(data)
            await writer.drain()

    async def connect(self, reader, writer):
        if not self.online:
            writer.close()
            return
        self.writers.add(writer)
        other = None
        tasks = []
        try:
            remote, other = await asyncio.open_connection(self.redis.hostname, self.redis.port or 6379)
            tasks = [asyncio.create_task(self.pipe(reader, other)), asyncio.create_task(self.pipe(remote, writer))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            if other:
                other.close()
            self.writers.discard(writer)

    def cut(self):
        self.online = False
        for writer in tuple(self.writers):
            writer.close()


async def main():
    redis_url = os.environ["REDIS_URL"]
    link = RedisLink(redis_url)
    proxy = await asyncio.start_server(link.connect, "127.0.0.1", 0)
    port = proxy.sockets[0].getsockname()[1]
    channel = "sse-benchmark:" + uuid4().hex
    writer = wakeups.RunEventWakeups(redis_url, channel)
    api = wakeups.RunEventWakeups(f"redis://127.0.0.1:{port}/0", channel)
    wakeups.run_event_wakeups, runs.run_event_wakeups = writer, api
    writer.start()
    api.start()
    engine = create_async_engine(os.environ["POSTGRES_URL"], pool_size=5, max_overflow=10, pool_timeout=5)
    db.engine = engine
    db.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    commits = {}
    selects, measured = 0, False

    @event.listens_for(Session, "after_commit")
    def record_commit(session):
        if key := session.info.pop("probe_event", None):
            commits[key] = time.perf_counter()

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def count_sql(conn, cursor, statement, parameters, context, executemany):
        nonlocal selects
        if measured and SSE.get() and statement.startswith("SELECT"):
            selects += 1

    try:
        await asyncio.wait_for(api.ready.wait(), 5)
        async with Redis.from_url(redis_url) as client:
            redis_version = (await client.info("server"))["redis_version"]
        await db.create_app_tables()
        async with db.session_scope() as session:
            version = await session.scalar(text("SHOW server_version"))
            user = await auth_repository.create_user(session, username="owner", password_hash="unused")
            await auth_repository.create_session(session, user_id=user.id, token_hash=auth.token_digest(TOKEN), ttl_seconds=3600)
            thread = Thread(user_id=user.id, title="SSE benchmark")
            session.add(thread)
            await session.flush()
            rows = [Run(user_id=user.id, thread_id=thread.id, queue_sequence=i+1, status="running") for i in range(100)]
            session.add_all(rows)
            await session.flush()
            ids = [row.id for row in rows]

        ref = "0bea7f2"
        baseline = types.ModuleType("sse_wakeup_baseline")
        sys.modules[baseline.__name__] = baseline
        code = subprocess.check_output(["git", "show", f"{ref}:backend/app/api/runs.py"], encoding="utf-8")
        exec(compile(code, "baseline_runs.py", "exec"), baseline.__dict__)
        apps = {}
        for key, module in [("before", baseline), ("after", runs)]:
            app = FastAPI()
            app.include_router(module.router)
            apps[key] = app
        cookie = auth.settings.auth_cookie_name

        async def stream(app, run_id, started, delivered, terminal, cursor=0):
            path = f"/api/v2/runs/{run_id}/events/stream"
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    started.set_result(message["status"])
                elif body := message.get("body", b""):
                    if body.startswith(b"id: "):
                        seq = int(body.splitlines()[0][4:])
                        delivered[(run_id, seq)] = time.perf_counter()
                    elif body.startswith(b"event: run.terminal"):
                        terminal.set()

            marker = SSE.set(True)
            try:
                await app({"type":"http", "asgi":{"version":"3.0","spec_version":"2.4"}, "http_version":"1.1",
                           "method":"GET", "scheme":"http", "path":path, "raw_path":path.encode(),
                           "root_path":"", "query_string":f"after_seq={cursor}".encode(),
                           "headers":[(b"cookie", f"{cookie}={TOKEN}".encode())],
                           "server":("test",80), "client":("test",123)}, receive, send)
            finally:
                SSE.reset(marker)

        cursors = dict.fromkeys(ids, 0)

        async def emit(run_id, *, terminal=False):
            async with db.session_scope() as session:
                if terminal:
                    row = await session.get(Run, run_id)
                    row.status, row.delivery_status = "completed", "delivered"
                recorded = await event_repository.append(session, run_id, "answer.delta", {"text":"probe"})
                key = run_id, recorded.seq
                session.info["probe_event"] = key
            cursors[run_id] = key[1]
            return key

        async def scenario(count, active, variant, samples=80):
            nonlocal selects, measured
            app = apps[variant]
            tasks, received, statuses = [], {}, []
            try:
                for run_id in ids[:count]:
                    start = asyncio.get_running_loop().create_future()
                    tasks.append(asyncio.create_task(stream(app, run_id, start, received, asyncio.Event(), cursors[run_id])))
                    statuses.append(await asyncio.wait_for(start, 5))
                await asyncio.sleep(4)
                selects = 0
                measured = True
                start_time = time.perf_counter()
                ordinary = []
                expected = []

                async def ordinary_read(client, index):
                    target = start_time + index / 10
                    await asyncio.sleep(max(0, target - time.perf_counter()))
                    response = await client.get(f"/api/v2/runs/{ids[index % count]}")
                    ordinary.append((response.status_code, (time.perf_counter() - target)*1000))

                async def write_events():
                    for tick in range(7):
                        await asyncio.sleep(max(0, start_time + 0.2 + tick - time.perf_counter()))
                        expected.extend(await asyncio.gather(*(emit(run_id) for run_id in ids[:5])))

                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                             base_url="http://test", cookies={cookie:TOKEN}) as client:
                    work = [ordinary_read(client, i) for i in range(samples)]
                    if active:
                        work.append(write_events())
                    await asyncio.gather(*work)
                duration = time.perf_counter() - start_time
                measured = False
                query_count = selects
                deadline = time.perf_counter() + 6
                while set(expected) - received.keys() and time.perf_counter() < deadline:
                    await asyncio.sleep(.05)
                delivery_ms = [(received[key] - commits[key])*1000 for key in expected if key in received]
                result = {"variant":variant, "streams":count, "active_streams":5 if active else 0,
                          "sse_200":statuses.count(200), "streams_alive":sum(not task.done() for task in tasks),
                          "ordinary_200":sum(status == 200 for status, _ in ordinary),
                          "ordinary_requests":len(ordinary), "ordinary_p95_ms":p95([ms for _,ms in ordinary]),
                          "sse_selects":query_count, "sse_selects_per_second":round(query_count/duration, 2),
                          "window_seconds":round(duration,2), "events_expected":len(expected),
                          "events_delivered":len(delivery_ms), "commit_to_sse_frame_p95_ms":p95(delivery_ms)}
                print(json.dumps(result), file=sys.stderr, flush=True)
                assert result["sse_200"] == result["streams_alive"] == count and len(expected) == len(delivery_ms), result
                return result
            finally:
                measured = False
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        if os.environ.get("SSE_PROBE_MODE") == "steady-idle":
            results = [await scenario(100, False, variant, samples=280) for variant in ("before", "after")]
            print(json.dumps({"postgres":version, "redis":redis_version, "baseline_ref":ref,
                              "results":results}, indent=2))
            return

        results = []
        for count, active, order in [(15, False, ("before", "after")), (15, True, ("after", "before")),
                                     (100, False, ("after", "before")), (100, True, ("before", "after"))]:
            for variant in order:
                results.append(await scenario(count, active, variant))

        received, terminal = {}, asyncio.Event()
        start = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(stream(apps["after"], ids[-1], start, received, terminal, cursors[ids[-1]]))
        try:
            assert await start == 200
            link.cut()
            async with asyncio.timeout(5):
                while api.ready.is_set():
                    await asyncio.sleep(.025)
            missing_hint = await emit(ids[-1])
            async with asyncio.timeout(6):
                while missing_hint not in received:
                    await asyncio.sleep(.025)
            fallback_ms = (received[missing_hint] - commits[missing_hint])*1000
            # Keep Redis cut through the terminal commit as well.
            last = await emit(ids[-1], terminal=True)
            await asyncio.wait_for(terminal.wait(), 6)
            assert last in received
            link.online = True
            await asyncio.wait_for(api.ready.wait(), 6)
            with api.watch(ids[-2]) as woken:
                await emit(ids[-2])
                await asyncio.wait_for(woken.wait(), 3)
            outage = {"event_received_while_disconnected":True, "fallback_event_ms":round(fallback_ms,2),
                      "terminal_received_while_disconnected":True,
                      "terminal_commit_to_last_frame_ms":round((received[last]-commits[last])*1000,2),
                      "redis_notification_after_reconnect":True}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        print(json.dumps({"postgres":version, "redis":redis_version, "baseline_ref":ref, "results":results,
                          "outage":outage}, indent=2))
    finally:
        await asyncio.gather(writer.stop(), api.stop())
        link.cut()
        proxy.close()
        await proxy.wait_closed()
        async with engine.begin() as conn:
            for schema in (os.environ["POSTGRES_SCHEMA"], os.environ["LANGGRAPH_SCHEMA"]):
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
