"""Benchmark SSE SQL polling on isolated PostgreSQL. Run from repo root with backend on PYTHONPATH and an explicit disposable SSE_PROBE_DSN."""
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import types
from contextvars import ContextVar
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ["POSTGRES_URL"] = os.environ["SSE_PROBE_DSN"]
os.environ["POSTGRES_SCHEMA"] = "sse_probe_" + uuid4().hex[:12]
os.environ["LANGGRAPH_SCHEMA"] = os.environ["POSTGRES_SCHEMA"] + "_graph"
os.environ["ALLOW_ANONYMOUS_DEFAULT_USER"] = "false"

from app import auth, db
from app.api import runs
from app.models.orm import Run, Thread
from app.repositories.auth import auth_repository

TOKEN = uuid4().hex


async def main():
    engine = create_async_engine(os.environ["POSTGRES_URL"], pool_size=5, max_overflow=10, pool_timeout=1.0)
    db.engine = engine
    db.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        await db.create_app_tables()
        async with db.session_scope() as s:
            version = await s.scalar(text("SHOW server_version"))
            user = await auth_repository.create_user(s, username="owner", password_hash="unused")
            await auth_repository.create_session(s, user_id=user.id, token_hash=auth.token_digest(TOKEN), ttl_seconds=3600)
            thread = Thread(user_id=user.id, title="SSE load probe")
            s.add(thread)
            await s.flush()
            run = Run(thread_id=thread.id, user_id=user.id, queue_sequence=1, status="running")
            s.add(run)
            await s.flush()
            run_id = run.id
        path = f"/api/v2/runs/{run_id}"
        stream = path + "/events/stream"

        ref = os.environ.get("SSE_BASELINE_REF", "68f79aa")
        baseline = types.ModuleType("sse_poll_baseline")
        sys.modules[baseline.__name__] = baseline
        source = subprocess.check_output(["git", "show", f"{ref}:backend/app/api/runs.py"], encoding="utf-8")
        exec(compile(source, f"{ref}:backend/app/api/runs.py", "exec"), baseline.__dict__)
        apps = {}
        for key, module in [("before", baseline), ("after", runs)]:
            app = FastAPI()
            app.include_router(module.router)
            apps[key] = app

        is_sse = ContextVar("is_sse", default=False)
        measured = False
        selects = 0

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def observe(conn, cursor, statement, parameters, context, executemany):
            nonlocal selects
            if measured and is_sse.get() and statement.startswith("SELECT"):
                selects += 1

        async def scenario(count, variant, trial):
            nonlocal measured, selects
            app = apps[variant]
            tasks, statuses = [], []
            async def open_stream(started):
                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}
                async def send(msg):
                    if msg["type"] == "http.response.start":
                        started.set_result(msg["status"])
                token = is_sse.set(True)
                try:
                    await app({"type":"http", "asgi":{"version":"3.0", "spec_version":"2.4"},
                               "http_version":"1.1", "method":"GET", "scheme":"http", "path":stream,
                               "raw_path":stream.encode(), "root_path":"", "query_string":b"",
                               "headers":[(b"cookie", f"{auth.settings.auth_cookie_name}={TOKEN}".encode())],
                               "server":("test",80), "client":("test",123)}, receive, send)
                finally:
                    is_sse.reset(token)
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                             base_url="http://test", cookies={auth.settings.auth_cookie_name:TOKEN}) as client:
                    for _ in range(count):
                        started = asyncio.get_running_loop().create_future()
                        tasks.append(asyncio.create_task(open_stream(started)))
                        statuses.append(await asyncio.wait_for(started, 5))
                    await asyncio.sleep(4)
                    selects = 0
                    measured = True
                    start = time.perf_counter()
                    results = []
                    async def get_at(index):
                        target = start + index * 0.1
                        await asyncio.sleep(max(0, target - time.perf_counter()))
                        response = await client.get(path)
                        results.append((response.status_code, (time.perf_counter()-target)*1000))
                    await asyncio.gather(*(get_at(index) for index in range(100)))
                    duration = time.perf_counter() - start
                    measured = False
                    result = {"variant":variant, "trial":trial, "streams":count, "sse_200":statuses.count(200),
                              "streams_alive":sum(not task.done() for task in tasks), "ordinary_200":sum(code == 200 for code, _ in results),
                              "ordinary_requests":len(results), "ordinary_p95_ms":round(statistics.quantiles([ms for _, ms in results],n=20,method="inclusive")[-1],2),
                              "sse_selects":selects, "sse_selects_per_second":round(selects/duration,2),
                              "window_seconds":round(duration,2)}
                    assert result["sse_200"] == result["streams_alive"] == count, result
                    print(json.dumps(result), file=sys.stderr, flush=True)
                    return result
            finally:
                measured = False
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        results = []
        for count, trial, order in [(15,1,("before","after")), (100,1,("before","after")), (100,2,("after","before"))]:
            for variant in order:
                results.append(await scenario(count, variant, trial))
        print(json.dumps({"postgres":version, "fastapi":__import__("fastapi").__version__, "baseline_ref":ref,
                          "pool_size":5, "max_overflow":10, "pool_timeout_seconds":1, "warmup_seconds":4,
                          "ordinary_request_interval_seconds":0.1, "results":results}, indent=2))
    finally:
        async with engine.begin() as conn:
            for schema in (os.environ["POSTGRES_SCHEMA"], os.environ["LANGGRAPH_SCHEMA"]):
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()

asyncio.run(main())
