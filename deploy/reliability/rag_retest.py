"""RAG-only load measurement for the disposable concurrency stack."""
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
from uuid import uuid4

from sqlalchemy import text

from concurrency_benchmark import seed
from performance_reliability import ready, state, sustained
from app.agent.mcp.client import MCPClientManager
from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.db import close_db, session_scope
from app.mcp_tools.arguments import ChunkSearchArgs
from app.services.vector_store import vector_store


async def prepare():
    await ready()
    _, user, _, run, label = await seed()
    await state({'rag':run, 'user':user, 'label':label})
    return await metadata()


async def metadata():
    health = await ready()
    async with session_scope() as session:
        postgres = await session.scalar(text('SHOW server_version'))
        papers = await session.scalar(text('SELECT count(*) FROM app.papers'))
        chunks = await session.scalar(text('SELECT count(*) FROM app.chunks'))
        bm25 = await session.scalar(text("SELECT (payload->>'doc_count')::integer FROM app.bm25_state WHERE key = 'corpus'"))
    indexed = vector_store._client.count(collection_name=settings.qdrant_collection, exact=True).count
    assert indexed == bm25 == 144 and papers == 12
    return {'readiness':health, 'postgres':postgres, 'mcp':version('mcp'),
            'papers':papers, 'indexed_chunks':indexed, 'bm25_documents':bm25,
            'relational_chunks':chunks, 'embedding':'fixed 3D vector, 20ms delay',
            'client_deadline_seconds':8, 'duration_seconds_below_32':15}


async def measure():
    await ready()
    fixture = await state()
    manager = MCPClientManager()
    errors = Counter()
    async def search(index):
        context = ToolContext(run_id=fixture['rag'], user_id=fixture['user'], tool_call_id=uuid4().hex,
            allowed_tools=['search_chunks'], read_only_scope=True)
        try:
            value = await manager.execute('search_chunks',
                ChunkSearchArgs(query=f'neural retrieval topic{index % 12}', k=5), context)
            assert len(value['chunks']) == len(value['evidence']) == 5
        except Exception as exc:
            errors[type(exc).__name__] += 1
            raise
    await search(0)
    rows = []
    for concurrency in (1, 4, 8, 16, 32, 64):
        observations, observation_errors = [], []
        async def observe():
            while True:
                try:
                    async with session_scope() as session:
                        sample = (await session.execute(text("""
                            SELECT count(*) FILTER (WHERE state = 'idle in transaction'
                                AND query ILIKE '%tool_operations%') AS idle_tools,
                                count(*) FILTER (WHERE state = 'idle in transaction') AS idle_transactions,
                                count(*) FILTER (WHERE state = 'active') AS active,
                                count(*) AS connections
                            FROM pg_stat_activity WHERE datname = current_database()
                        """))).one()
                    observations.append(dict(sample._mapping))
                except Exception as exc:
                    observation_errors.append(type(exc).__name__)
                await asyncio.sleep(.25)
        sampler = asyncio.create_task(observe())
        try:
            row = await sustained(concurrency, search, duration=15,
                total=concurrency * 2 if concurrency >= 32 else None)
        finally:
            sampler.cancel()
            await asyncio.gather(sampler, return_exceptions=True)
        row['database_observations'] = len(observations)
        row['database_peak'] = {key:max((sample[key] for sample in observations), default=0)
            for key in ('idle_tools', 'idle_transactions', 'active', 'connections')}
        row['observation_errors'] = dict(Counter(observation_errors))
        rows.append(row)
        if row['error_percent'] > 5:
            break
    await asyncio.sleep(3)
    recovery = await sustained(1, search, total=1)
    return {'levels':rows, 'post_load_single_request':recovery,
            'observed_exception_types':dict(errors),
            'stop_policy':'stop increasing concurrency after >5% errors; 8s client deadline',
            'checks':'five chunks and five evidence records, unique tool call IDs'}


async def main():
    assert settings.postgres_url == 'postgresql+asyncpg://bench:bench-only@postgres:5432/bench'
    assert settings.qdrant_collection == 'concurrency_benchmark'
    try:
        result = await {'prepare':prepare, 'metadata':metadata, 'measure':measure}[sys.argv[1]]()
        print(json.dumps({'measured_at_utc':datetime.now(timezone.utc).isoformat(), 'result':result}, indent=2))
    finally:
        await close_db()


if __name__ == '__main__':
    asyncio.run(main())
