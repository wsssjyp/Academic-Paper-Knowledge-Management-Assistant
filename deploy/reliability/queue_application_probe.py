"""README HTTP probes plus real durable Run execution, only in an isolated stack."""
import asyncio
from collections import Counter
import json
import sys
import time
from uuid import uuid4

from langchain_core.messages import AIMessage
from redis.asyncio import Redis
from sqlalchemy import select

import performance_reliability as base
from app.config import settings
from app.db import session_scope, close_db
from app.models.orm import Run
from app.models.task_dispatch import TaskDispatch
from app.services.task_dispatch import broker, ROUTES, RUN, RUN_KINDS, consume, publish_due


async def admission_ready():
    """Workers are intentionally disabled for the README admission-only comparison.

    Keep the actual degraded health payload; allow only the known missing consumers.
    """
    async with base.client() as api:
        for _ in range(45):
            try:
                response = await api.get('/api/v2/health')
                value = response.json()
                deps = value['dependencies']
                issues = value['task_queue']['issues']
                if (all(deps[key] == 'ok' for key in ('postgres','redis','qdrant','mcp'))
                    and all(issue.startswith('no_consumers:') for issue in issues)):
                    return {**value, 'http_status':response.status_code,
                        'benchmark_workers_intentionally_disabled':True}
            except Exception:
                pass
            await asyncio.sleep(1)
    raise RuntimeError('Isolated core dependencies did not become ready')


async def topology():
    channel = await broker.channel()
    try:
        for route in ROUTES.values():
            await broker.topology(channel, route)
    finally:
        await channel.close()


class FixedModel:
    calls = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        await asyncio.sleep(.020)
        return AIMessage(content='{"summary":"Deterministic benchmark answer","claims":[],"citations":[]}')


async def execution():
    from app.agent.resources import AgentResources
    from app.agent.runtime.core import AgentRuntime
    from app.agent.runtime.run_manager import RunManager
    from app.agent.tools.capabilities import ToolRegistry
    from app.repositories.conversation import conversation_repository as repo

    resources = AgentResources()
    stop = asyncio.Event()
    tasks = []
    ids = []
    try:
        await resources.initialize()
        assert resources.backend == 'postgres'
        model = FixedModel()
        manager = RunManager(AgentRuntime(model=model, tools=ToolRegistry(),
            checkpointer=resources.checkpointer, store=resources.store))
        user_id = str(uuid4())
        # The normal RabbitMQ lane runs six tasks concurrently.
        routes = [RUN]
        tasks = [asyncio.create_task(consume('run',manager.execute_dispatch,
            stop_event=stop,route=route))
            for index,route in enumerate(routes)]
        await asyncio.sleep(1)
        start = time.perf_counter()
        for index in range(128):
            async with session_scope() as session:
                thread = await repo.create_thread(session,user_id=user_id,title=f'Execution {index}')
                run = await repo.create_run(session,thread_id=thread.id,user_id=user_id,
                    goal='Produce a deterministic benchmark answer',idempotency_key=f'execution-{index}')
                ids.append(run.id)
        admission_seconds = time.perf_counter()-start

        async def dispatch():
            while not stop.is_set():
                await publish_due(kinds=RUN_KINDS)
                await asyncio.sleep(2)
        tasks.append(asyncio.create_task(dispatch()))
        deadline = time.monotonic()+240
        while True:
            async with session_scope() as session:
                rows = list(await session.scalars(select(Run).where(Run.id.in_(ids))))
                intents = list(await session.scalars(select(TaskDispatch).where(TaskDispatch.target_id.in_(ids))))
            if all(row.delivery_status == 'delivered' for row in rows):
                break
            if any(row.status == 'failed' for row in rows):
                raise AssertionError([(row.id,row.status,row.error) for row in rows if row.status == 'failed'])
            assert time.monotonic() < deadline, dict(Counter(row.status for row in rows))
            await asyncio.sleep(.1)
        elapsed = time.perf_counter()-start
        # Delivery's queue reconciler can schedule another intent from a stale
        # queued snapshot after a concurrent claim. Terminal cleanup retires it;
        # business execution and checkpoints must still occur once per Run.
        await publish_due(kinds=RUN_KINDS)
        async with session_scope() as session:
            intents = list(await session.scalars(select(TaskDispatch).where(TaskDispatch.target_id.in_(ids))))
        assert {item.target_id for item in intents} == set(ids)
        assert all(item.consumed_at for item in intents), 'Unconsumed execution intent after terminal cleanup'
        initial_intents = {}
        for item in sorted(intents,key=lambda row:row.created_at):
            initial_intents.setdefault(item.target_id,item)
        assert all(row.status == 'completed' for row in rows)
        assert model.calls == len(ids), 'Unexpected duplicate or skipped model execution'
        checkpoints = []
        for row in rows:
            saved = await resources.checkpointer.aget_tuple({'configurable':{'thread_id':row.thread_id}})
            assert saved and saved.checkpoint['channel_values']['control']['run_id'] == row.id
            checkpoints.append(saved.checkpoint['id'])
        async with Redis.from_url(settings.redis_url,decode_responses=True) as redis:
            stream_type = await redis.type('agent_run')
        assert stream_type == 'none', 'Unexpected Redis task fallback'
        return {'transport':'rabbitmq','runs':len(ids),'completed':len(rows),
            'consumed_dispatches':len(intents),'persisted_checkpoints':len(checkpoints),
            'additional_retired_intents':len(intents)-len(ids),
            'model_calls':model.calls,'model_delay_ms':20,'normal_lane_concurrency':6,
            'admission_seconds':round(admission_seconds,3),'elapsed_seconds':round(elapsed,3),
            'completed_qps':round(len(ids)/elapsed,2),
            'created_to_delivered_ms':base.latency([(r.delivered_at-r.created_at).total_seconds()*1000 for r in rows]),
            'created_to_claim_ms':base.latency([(i.consumed_at-i.created_at).total_seconds()*1000 for i in initial_intents.values()]),
            'errors':0,'checkpoint_backend':resources.backend,'redis_run_stream_type':stream_type}
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await resources.close()


async def broker_down(s):
    async with base.client(s['token']) as api:
        key = uuid4().hex
        payload = {'goal':'Admit durably while RabbitMQ is unavailable'}
        response = await api.post(f"/api/v2/threads/{s['threads'][4]}/runs",json=payload,
            headers={'Idempotency-Key':key})
        assert response.status_code == 202
        read = await api.get('/api/v2/papers')
        health = await api.get('/api/v2/health')
        assert read.status_code == 200 and health.status_code == 503
        assert any(x.startswith('broker_unavailable:') for x in health.json()['task_queue']['issues'])
        s['broker_outage_admission'] = {'key':key,'payload':payload,'id':response.json()['id']}
    await base.state(s)
    async with session_scope() as session:
        intent = await session.scalar(select(TaskDispatch).where(TaskDispatch.target_id == response.json()['id']))
        assert intent and not intent.consumed_at
    return {'passed':True,'read_status':read.status_code,'admission_status':response.status_code,
        'readiness':health.json(),'durable_dispatches':1,'sse_with_redis':await base.live_delivery(s,5)}


async def broker_up(s):
    health = await admission_ready()
    saved = s['broker_outage_admission']
    async with base.client(s['token']) as api:
        response = await api.post(f"/api/v2/threads/{s['threads'][4]}/runs",json=saved['payload'],
            headers={'Idempotency-Key':saved['key']})
        assert response.status_code == 202 and response.json()['id'] == saved['id']
    async with session_scope() as session:
        intents = list(await session.scalars(select(TaskDispatch).where(TaskDispatch.target_id == saved['id'])))
        assert len(intents) == 1 and not intents[0].consumed_at
    return {'passed':True,'same_run_id':True,'durable_dispatches':1,'readiness':health,
        'workers_intentionally_disabled':True}


async def main():
    assert settings.postgres_url == 'postgresql+asyncpg://bench:bench-only@postgres:5432/bench'
    assert settings.qdrant_collection == 'concurrency_benchmark'
    base.ready = admission_ready
    phase = sys.argv[1]
    try:
        if phase != 'broker_down':
            await topology()
        if phase == 'execution':
            result = await execution()
        elif phase == 'prepare':
            result = await base.prepare()
        elif phase in ('broker_down','broker_up'):
            result = await globals()[phase](await base.state())
        else:
            result = await getattr(base,phase)(await base.state())
            if phase == 'recovery':
                result['core_dependencies_ready'] = True  # admission_ready already checked each core service
                result['workers_intentionally_disabled'] = True
        print(json.dumps({'phase':phase,'result':result},ensure_ascii=False,indent=2))
    finally:
        await broker.close()
        await close_db()


if __name__ == '__main__':
    asyncio.run(main())
