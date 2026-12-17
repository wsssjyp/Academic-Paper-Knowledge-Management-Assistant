"""Closed-loop load probe for the disposable concurrency Compose stack."""

import asyncio
import json
import os
import platform
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from redis.asyncio import Redis
from sqlalchemy import select, text

from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext
from app.auth import token_digest
from app.config import settings
from app.db import close_db, session_scope
from app.mcp_tools.arguments import ChunkSearchArgs
from app.models.orm import Paper, Run, Thread
from app.models.paper import ParsedPaper
from app.models.task_dispatch import TaskDispatch
from app.repositories.auth import auth_repository
from app.services.vector_store import vector_store

CONCURRENCY = (1, 4, 8, 16, 32, 64)
TIMEOUT = 8
PAPERS, CHUNKS = 12, 12


def progress(name, result):
    print(f"{name}: concurrency={result['concurrency']} outcomes={result['outcomes']}", file=sys.stderr, flush=True)


async def stage(concurrency, total, call):
    pending = iter(range(total))
    codes = Counter()
    elapsed_ok, elapsed_all = [], []

    async def worker():
        for i in pending:
            start = time.perf_counter()
            try:
                async with asyncio.timeout(TIMEOUT):
                    await call(i)
            except Exception as exc:
                code = getattr(exc, "code", type(exc).__name__)
                if isinstance(exc, httpx.HTTPStatusError):
                    code = f"HTTP {exc.response.status_code}"
                codes[str(code)] += 1
            else:
                codes["ok"] += 1
                elapsed_ok.append((time.perf_counter() - start) * 1000)
            elapsed_all.append((time.perf_counter() - start) * 1000)

    start = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    seconds = time.perf_counter() - start

    def latency(values):
        if not values:
            return None
        return {
            "p50": round(statistics.median(values), 2),
            "p95": round(statistics.quantiles(values, n=100, method="inclusive")[94], 2) if len(values) > 1 else None,
            "max": round(max(values), 2),
        }

    return {
        "concurrency": concurrency, "requests": total, "outcomes": dict(codes),
        "seconds": round(seconds, 3), "success_per_second": round(codes["ok"] / seconds, 2),
        "error_percent": round((1 - codes["ok"] / total) * 100, 2),
        "success_latency_ms": latency(elapsed_ok), "all_latency_ms": latency(elapsed_all),
    }


async def seed():
    run_label = uuid4().hex[:12]
    token = uuid4().hex
    async with session_scope() as session:
        user = await auth_repository.create_user(session, username=f"bench-{run_label}", password_hash="unused")
        await auth_repository.create_session(session, user_id=user.id, token_hash=token_digest(token), ttl_seconds=3600)
        threads = [Thread(user_id=user.id, title=f"Concurrency probe {i}") for i in range(65)]
        session.add_all(threads)
        await session.flush()
        run = Run(user_id=user.id, thread_id=threads[-1].id, queue_sequence=1, status="running",
                  input_json={"goal": "Search the paper library"})
        session.add(run)
        await session.flush()
    for i in range(PAPERS):
        key = f"concurrency-{run_label}-{i:02d}"
        paper = ParsedPaper(
            paper_id=key, title=f"Benchmark paper {i}", filename=f"{key}.pdf",
            chunks=[f"neural retrieval benchmark topic{i} section{j}" for j in range(CHUNKS)],
        )
        async with session_scope() as session:
            session.add(Paper(paper_id=key, title=paper.title, filename=paper.filename,
                              dedup_key=key, file_hash=key, status="ready"))
        async with session_scope() as session:
            await vector_store.index_paper(session, paper)
    return token, user.id, [thread.id for thread in threads[:-1]], run.id, run_label


async def main():
    assert settings.qdrant_collection == "concurrency_benchmark"
    assert settings.postgres_url == "postgresql+asyncpg://bench:bench-only@postgres:5432/bench"
    async with httpx.AsyncClient(base_url="http://api:8000", timeout=3, trust_env=False) as health:
        for i in range(30):
            try:
                readiness = (await health.get("/api/v2/health")).raise_for_status().json()
                break
            except httpx.HTTPError:
                if i == 29:
                    raise
                await asyncio.sleep(1)
    token, user_id, threads, rag_run, label = await seed()
    async with session_scope() as session:
        postgres = await session.scalar(text("SHOW server_version"))
    async with Redis.from_url(settings.redis_url) as redis:
        redis_version = (await redis.info("server"))["redis_version"]
    output = {"measured_at_utc": datetime.now(timezone.utc).isoformat(), "postgres": postgres,
              "redis": redis_version, "python": platform.python_version(), "logical_cpus": os.cpu_count(),
              "papers": PAPERS, "chunks": PAPERS * CHUNKS, "timeout_seconds": TIMEOUT,
              "readiness": readiness, "scenarios": {}}
    manager = MCPClientManager()

    async with httpx.AsyncClient(base_url="http://api:8000", timeout=None, trust_env=False,
                                 limits=httpx.Limits(max_connections=64, max_keepalive_connections=64),
                                 cookies={settings.auth_cookie_name: token}) as api:
        async def read(i):
            response = (await api.get("/api/v2/papers", params={"limit": 12})).raise_for_status()
            rows = response.json()
            if len(rows) != PAPERS or any(not row["paper_id"].startswith(f"concurrency-{label}-") for row in rows):
                raise ValueError("Unexpected paper list")

        async def search(i):
            ctx = ToolContext(run_id=rag_run, user_id=user_id, tool_call_id=uuid4().hex,
                              allowed_tools=["search_chunks"], read_only_scope=True)
            payload = await manager.execute("search_chunks", ChunkSearchArgs(query=f"neural retrieval topic{i % PAPERS}", k=5), ctx)
            if len(payload["chunks"]) != 5 or len(payload["evidence"]) != 5:
                raise ValueError("Expected five citable results")

        async def measure(name, call, levels, sample_count):
            await call(0)
            rows = output["scenarios"][name] = []
            for level in levels:
                result = await stage(level, sample_count(level), call)
                rows.append(result)
                progress(name, result)
                if result["error_percent"] > 5:
                    break

        await measure("paper_list", read, CONCURRENCY, lambda c: max(200, c * 8))
        for shared in (False, True):
            name = "admission_shared_thread" if shared else "admission_independent_threads"
            rows = output["scenarios"][name] = []
            for level in CONCURRENCY:
                batch = uuid4().hex
                accepted = {}

                async def admit(i):
                    thread = threads[0] if shared else threads[i % level]
                    response = (await api.post(f"/api/v2/threads/{thread}/runs",
                        json={"goal": "Concurrency admission probe"}, headers={"Idempotency-Key": f"{batch}-{i // 2}"}
                        if shared else {"Idempotency-Key": f"{batch}-{i}"})).raise_for_status()
                    body = response.json()
                    if response.status_code != 202 or body["status"] != "queued" or body["thread_id"] != thread:
                        raise ValueError("Expected a queued Run on the requested thread")
                    accepted[i] = (body["id"], body["thread_id"], body["queue_sequence"])

                total = max(32, 2 * level)
                result = await stage(level, total, admit)
                ids = {entry[0] for entry in accepted.values()}
                async with session_scope() as session:
                    durable = set((await session.scalars(select(TaskDispatch.target_id)
                        .where(TaskDispatch.target_id.in_(ids), TaskDispatch.consumed_at.is_(None)))).all())
                dups = sum(i in accepted and i + 1 in accepted and accepted[i] == accepted[i + 1]
                           for i in range(0, total, 2)) if shared else None
                result.update(distinct_runs=len(ids), durable_dispatches=len(durable), matched_idempotency_pairs=dups)
                if not result["error_percent"] and (durable != ids or
                    len(ids) != (total // 2 if shared else total) or (shared and dups != total // 2) or
                    len({(t, seq) for _, t, seq in set(accepted.values())}) != len(ids)):
                    raise ValueError("Admission violated durable dispatch, sequence or idempotency invariants")
                rows.append(result)
                progress(name, result)
                if result["error_percent"] > 5:
                    break

        await measure("rag_search_chunks", search, CONCURRENCY, lambda c: max(24, c * 3))
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    async def run():
        try:
            await main()
        finally:
            await close_db()
    asyncio.run(run())
