"""Real HTTP/DB fault probes for the disposable concurrency Compose stack."""
import asyncio
import json
import os
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from redis.asyncio import Redis
from sqlalchemy import func, select, text

from concurrency_benchmark import seed
from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext
from app.auth import token_digest
from app.config import settings
from app.db import close_db, session_scope
from app.mcp_tools.arguments import ChunkSearchArgs
from app.models.orm import Event, Run, Thread
from app.models.task_dispatch import TaskDispatch
from app.repositories.auth import auth_repository
from app.repositories.events import event_repository
from app.services.run_event_wakeups import run_event_wakeups

TIMEOUT = 8
DURATION = float(os.environ.get("PERFREL_DURATION", "15"))


def client(token=None):
    return httpx.AsyncClient(base_url="http://api:8000", timeout=20, trust_env=False,
        limits=httpx.Limits(max_connections=80, max_keepalive_connections=80),
        cookies={settings.auth_cookie_name: token} if token else {})


def latency(values):
    if not values:
        return None
    return {"p50": round(statistics.median(values), 2),
        "p95": round(statistics.quantiles(values, n=100, method="inclusive")[94], 2) if len(values) > 1 else values[0],
        "max": round(max(values), 2)}


async def state(value=None):
    async with session_scope() as session:
        if value is not None:
            await session.execute(text("CREATE TABLE IF NOT EXISTS public.perfrel_control (id text PRIMARY KEY, payload jsonb NOT NULL)"))
            await session.execute(text("INSERT INTO public.perfrel_control VALUES ('state', CAST(:value AS jsonb)) "
                "ON CONFLICT (id) DO UPDATE SET payload = excluded.payload"), {"value": json.dumps(value)})
        else:
            return await session.scalar(text("SELECT payload FROM public.perfrel_control WHERE id = 'state'"))


async def ready():
    async with client() as api:
        for attempt in range(45):
            try:
                response = await api.get("/api/v2/health")
                if response.status_code == 200:
                    return response.json()
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
    raise RuntimeError("Isolated API did not become ready")


async def sustained(concurrency, call, *, duration=DURATION, total=None):
    outcomes, samples, successes = Counter(), [], []
    start = time.perf_counter()
    index = 0

    async def worker():
        nonlocal index
        while (time.perf_counter() - start < duration) if total is None else index < total:
            number = index
            index += 1
            began = time.perf_counter()
            ok = False
            try:
                async with asyncio.timeout(TIMEOUT):
                    await call(number)
                code, ok = "ok", True
            except Exception as exc:
                code = str(getattr(exc, "code", type(exc).__name__))
                if isinstance(exc, httpx.HTTPStatusError):
                    code = f"HTTP {exc.response.status_code}"
            elapsed = (time.perf_counter() - began) * 1000
            outcomes[code] += 1
            samples.append(elapsed)
            if ok:
                successes.append(elapsed)
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    elapsed = time.perf_counter() - start
    result = {"concurrency": concurrency, "issue_window_seconds": duration if total is None else None,
        "elapsed_seconds": round(elapsed, 3), "requests": len(samples), "outcomes": dict(outcomes),
        "success_qps": round(outcomes["ok"] / elapsed, 2),
        "error_percent": round(100 * (1 - outcomes["ok"] / len(samples)), 2),
        "all_latency_ms": latency(samples), "success_latency_ms": latency(successes)}
    print(f"measured concurrency={concurrency}: {outcomes}", file=sys.stderr, flush=True)
    return result


async def frames(api, run_id, headers=None, after=0, stop_seq=None):
    rows, frame = [], {}
    async with api.stream("GET", f"/api/v2/runs/{run_id}/events/stream",
                          params={"after_seq": after}, headers=headers or {}) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line:
                if frame:
                    rows.append(frame)
                    if frame.get("event") == "run.terminal" or (stop_seq and int(frame.get("id", 0)) >= stop_seq):
                        return rows
                frame = {}
            elif not line.startswith(":") and ":" in line:
                key, value = line.split(":", 1)
                frame[key] = value.strip()
    return rows


async def append(run_id, key):
    async with session_scope() as session:
        item = await event_repository.append(session, run_id, "probe.delta", {"marker": key})
        sequence = item.seq
    return sequence


async def prepare():
    health = await ready()
    token, user, threads, rag, label = await seed()
    other_token = uuid4().hex
    async with session_scope() as session:
        stranger = await auth_repository.create_user(session, username="stranger-" + label, password_hash="unused")
        await auth_repository.create_session(session, user_id=stranger.id, token_hash=token_digest(other_token), ttl_seconds=3600)
        terminal = Run(user_id=user, thread_id=threads[0], queue_sequence=1000000, status="cancelled")
        live = Run(user_id=user, thread_id=threads[1], queue_sequence=1000000, status="running")
        session.add_all([terminal, live])
        await session.flush()
        for i in range(205):
            await event_repository.append(session, terminal.id, "probe.delta", {"index": i})
        pg = await session.scalar(text("SHOW server_version"))
    async with Redis.from_url(settings.redis_url) as redis:
        redis_version = (await redis.info("server"))["redis_version"]
    async with client(token) as api:
        payload = {"goal": "Persistent idempotency reliability probe"}
        key = uuid4().hex
        admitted = (await api.post(f"/api/v2/threads/{threads[2]}/runs", json=payload,
            headers={"Idempotency-Key": key})).raise_for_status().json()
    await state(dict(token=token, other_token=other_token, user=user, threads=threads, rag=rag,
        label=label, terminal=terminal.id, live=live.id, key=key, admitted=admitted, payload=payload))
    return {"readiness": health, "postgres": pg, "redis": redis_version, "corpus_papers": 12,
        "corpus_chunks": 144, "sse_fixture_events": 205, "logical_cpus": os.cpu_count()}


async def load(s):
    results = {}
    async with client(s["token"]) as api:
        async def read(i):
            rows = (await api.get("/api/v2/papers")).raise_for_status().json()
            assert len(rows) == 12
        await read(0)
        results["paper_list"] = [await sustained(c, read) for c in (1, 16, 64)]
        results["run_admission"] = []
        for concurrency in (16, 64):
            batch, accepted = uuid4().hex, set()
            async def admit(i):
                response = await api.post(f"/api/v2/threads/{s['threads'][i % concurrency]}/runs",
                    json={"goal": "Sustained load admission"}, headers={"Idempotency-Key": f"{batch}-{i}"})
                response.raise_for_status()
                body = response.json()
                assert response.status_code == 202 and body["status"] == "queued"
                accepted.add(body["id"])
            row = await sustained(concurrency, admit)
            async with session_scope() as session:
                persisted = set((await session.scalars(select(TaskDispatch.target_id)
                    .where(TaskDispatch.target_id.in_(accepted), TaskDispatch.consumed_at.is_(None)))).all())
                stored = set((await session.scalars(select(Run.id).where(Run.id.in_(accepted)))).all())
            row["accepted_runs"] = len(accepted)
            row["persisted_runs"] = len(stored)
            row["durable_dispatches"] = len(persisted)
            row["durability_check_passed"] = persisted == stored == accepted
            results["run_admission"].append(row)
    return results


async def baseline(s):
    results = []
    async def check(name, body):
        start = time.perf_counter()
        try:
            detail = await body()
            results.append({"name": name, "passed": True, "detail": detail,
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)})
        except Exception as exc:
            results.append({"name": name, "passed": False, "error": f"{type(exc).__name__}: {exc}"[:500]})
    async with client(s["token"]) as api, client(s["other_token"]) as other, client() as anonymous:
        async def permissions():
            attempts = []
            for path, method in [(f"/runs/{s['admitted']['id']}", "GET"),
                (f"/runs/{s['terminal']}/events", "GET"),
                (f"/runs/{s['terminal']}/events/stream", "GET"),
                (f"/threads/{s['threads'][0]}/runs", "POST")]:
                response = await other.request(method, "/api/v2" + path,
                    **({"json": {"goal": "Forbidden probe"}} if method == "POST" else {}))
                attempts.append(response.status_code)
                assert response.status_code == 404, (path, response.status_code)
            for cookie in (None, "invalid-session"):
                response = await anonymous.get("/api/v2/papers",
                    headers={"Cookie": f"{settings.auth_cookie_name}={cookie}"} if cookie else {})
                attempts.append(response.status_code)
                assert response.status_code == 401
            return {"foreign_resource_attempts": 4, "anonymous_or_invalid_attempts": 2, "statuses": attempts}
        await check("http_permissions", permissions)

        async def idempotency():
            ids = []
            async def repeat(i):
                response = await api.post(f"/api/v2/threads/{s['threads'][2]}/runs",
                    json=s["payload"], headers={"Idempotency-Key": s["key"]})
                response.raise_for_status()
                ids.append(response.json()["id"])
            row = await sustained(32, repeat, total=64)
            assert row["outcomes"] == {"ok": 64} and set(ids) == {s["admitted"]["id"]}
            conflict = await api.post(f"/api/v2/threads/{s['threads'][2]}/runs",
                json={"goal": "Different input"}, headers={"Idempotency-Key": s["key"]})
            assert conflict.status_code == 409
            async with session_scope() as session:
                count = await session.scalar(select(func.count()).select_from(TaskDispatch)
                    .where(TaskDispatch.target_id == s["admitted"]["id"]))
            assert count == 1
            return {"requests": 64, "distinct_runs": len(set(ids)), "durable_dispatches": count, "conflict_status": 409}
        await check("admission_idempotency_and_conflict", idempotency)

        async def replay():
            full = await frames(api, s["terminal"])
            full_ids = [int(x["id"]) for x in full if "id" in x]
            assert full_ids == list(range(1, 206)) and full[-1]["event"] == "run.terminal"
            first = await frames(api, s["terminal"], stop_seq=97)
            resumed = await frames(api, s["terminal"], {"Last-Event-ID": "97"})
            combined = [int(x["id"]) for x in first + resumed if "id" in x]
            assert combined == full_ids and resumed[-1]["event"] == "run.terminal"
            high = await frames(api, s["terminal"], {"Last-Event-ID": "100"}, after=190)
            assert [int(x["id"]) for x in high if "id" in x] == list(range(191, 206))
            return {"events": 205, "replayed_after_disconnect": 108, "duplicates": 0,
                "missing": 0, "terminal_received": True, "cursor_max_rule": True}
        await check("sse_pagination_disconnect_resume", replay)

        async def rollback():
            async with session_scope() as session:
                await event_repository.append(session, s["live"], "probe.rollback", {})
                await session.rollback()
            events = (await api.get(f"/api/v2/runs/{s['live']}/events")).raise_for_status().json()
            assert events == []
            return {"uncommitted_events_visible": 0}
        await check("rolled_back_event_invisibility", rollback)

        async def mcp_scope():
            context = ToolContext(run_id=s["rag"], user_id=str(uuid4()), tool_call_id=uuid4().hex,
                allowed_tools=["search_chunks"], read_only_scope=True)
            try:
                await MCPClientManager().execute("search_chunks", ChunkSearchArgs(query="retrieval"), context)
            except Exception as exc:
                assert getattr(exc, "code", None) == "forbidden", type(exc).__name__
                return {"unauthorized_calls": 1, "rejected": 1, "code": "forbidden"}
            raise AssertionError("MCP accepted a foreign user")
        await check("mcp_user_scope", mcp_scope)
    return results


async def recovery(s):
    health = await ready()
    async with client(s["token"]) as api:
        replay = (await api.post(f"/api/v2/threads/{s['threads'][2]}/runs", json=s["payload"],
            headers={"Idempotency-Key": s["key"]})).raise_for_status().json()
        rows = await frames(api, s["terminal"], {"Last-Event-ID": "97"})
    async with session_scope() as session:
        count = await session.scalar(select(func.count()).select_from(TaskDispatch)
            .where(TaskDispatch.target_id == s["admitted"]["id"], TaskDispatch.consumed_at.is_(None)))
    passed = replay["id"] == s["admitted"]["id"] and count == 1 and (
        [int(x["id"]) for x in rows if "id" in x] == list(range(98, 206)))
    return {"passed": passed, "api_and_mcp_ready": health["status"] == "ok",
        "same_run_id": replay["id"] == s["admitted"]["id"], "durable_dispatches": count,
        "replayed_events": sum("id" in x for x in rows)}


async def live_delivery(s, count):
    elapsed = []
    run_event_wakeups.start()
    try:
        async with client(s["token"]) as api:
            for _ in range(count):
                async with session_scope() as session:
                    cursor = await session.scalar(select(func.max(Event.seq)).where(Event.run_id == s["live"])) or 0
                # Consume an initial committed marker, proving the HTTP stream is attached.
                initial = await append(s["live"], uuid4().hex)
                opened, delivered = asyncio.Event(), asyncio.Event()
                async def consume():
                    async with api.stream("GET", f"/api/v2/runs/{s['live']}/events/stream",
                                          params={"after_seq": cursor}) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if line == f"id: {initial}":
                                opened.set()
                            if line == f"id: {initial + 1}":
                                delivered.set()
                                return
                task = asyncio.create_task(consume())
                try:
                    await asyncio.wait_for(opened.wait(), 5)
                    start = time.perf_counter()
                    sequence = await append(s["live"], uuid4().hex)
                    committed = time.perf_counter()
                    assert sequence == initial + 1
                    await asyncio.wait_for(delivered.wait(), 8)
                    elapsed.append({"commit_to_http_ms": round((time.perf_counter() - committed) * 1000, 2),
                        "write_and_delivery_ms": round((time.perf_counter() - start) * 1000, 2)})
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    finally:
        await run_event_wakeups.stop()
    return {"passed": len(elapsed) == count, "events": count, "samples": elapsed,
        "commit_to_http_ms": latency([x["commit_to_http_ms"] for x in elapsed])}


async def redis_down(s):
    async with client(s["token"]) as api:
        read = (await api.get("/api/v2/papers")).status_code
        key = uuid4().hex
        payload = {"goal": "Admission while Redis is stopped"}
        response = await api.post(f"/api/v2/threads/{s['threads'][3]}/runs",
            json=payload, headers={"Idempotency-Key": key})
        body = response.json()
        health = (await api.get("/api/v2/health")).status_code
        assert read == 200 and response.status_code == 202 and health == 503
    async with session_scope() as session:
        dispatch = await session.scalar(select(func.count()).select_from(TaskDispatch)
            .where(TaskDispatch.target_id == body["id"]))
    s["outage_admission"] = {"key": key, "payload": payload, "id": body["id"]}
    await state(s)
    stream = await live_delivery(s, 5)
    return {"passed": dispatch == 1 and stream["passed"], "read_status": read,
        "admission_status": response.status_code, "readiness_status": health,
        "durable_dispatches": dispatch, "fallback_sse": stream}


async def redis_up(s):
    await ready()
    async with client(s["token"]) as api:
        saved = s["outage_admission"]
        body = (await api.post(f"/api/v2/threads/{s['threads'][3]}/runs", json=saved["payload"],
            headers={"Idempotency-Key": saved["key"]})).raise_for_status().json()
    await asyncio.sleep(2)
    streaming = await live_delivery(s, 10)
    return {"passed": body["id"] == saved["id"] and streaming["passed"],
        "same_outage_run_id": body["id"] == saved["id"], "sse_after_reconnect": streaming}


async def rag(s, levels=(1, 4, 8, 16), extended=False):
    manager = MCPClientManager()
    async def search(i):
        context = ToolContext(run_id=s["rag"], user_id=s["user"], tool_call_id=uuid4().hex,
            allowed_tools=["search_chunks"], read_only_scope=True)
        value = await manager.execute("search_chunks", ChunkSearchArgs(query=f"neural retrieval topic{i % 12}", k=5), context)
        assert len(value["chunks"]) == len(value["evidence"]) == 5
    await search(0)
    rows = []
    for c in levels:
        observations = []
        async def observe():
            while True:
                async with session_scope() as session:
                    count = await session.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND state = 'idle in transaction' AND query ILIKE '%tool_operations%'"))
                observations.append(count)
                await asyncio.sleep(0.5)
        sampler = asyncio.create_task(observe())
        try:
            total = (c * 2 if c >= 32 else None) if extended else (32 if c == 16 else None)
            row = await sustained(c, search, total=total)
        finally:
            sampler.cancel()
            await asyncio.gather(sampler, return_exceptions=True)
        row["max_idle_tool_transactions"] = max(observations, default=0)
        row["database_observations"] = len(observations)
        rows.append(row)
        if row["error_percent"] > 5:
            break
    return rows


async def rag_stress(s):
    return await rag(s, levels=(16, 32), extended=True)


async def main():
    assert settings.postgres_url == "postgresql+asyncpg://bench:bench-only@postgres:5432/bench"
    assert settings.qdrant_collection == "concurrency_benchmark"
    phase = sys.argv[1]
    try:
        value = await prepare() if phase == "prepare" else await globals()[phase](await state())
        print(json.dumps({"phase": phase, "measured_at_utc": datetime.now(timezone.utc).isoformat(),
            "result": value}, ensure_ascii=False, indent=2))
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
