"""Execute one isolated RabbitMQ ingestion workload. No business source is edited."""
import asyncio
import hashlib
import json
import os
import threading
import time
import traceback
from pathlib import Path
from uuid import uuid4

import httpx
import psutil
from sqlalchemy import func, select
from starlette.datastructures import UploadFile

from app.config import settings
from app.db import close_db, session_scope
from app.models.orm import Paper, PaperChunk, Upload
from app.repositories.auth import auth_repository

ROOT = Path('/ab')
CASE = os.environ['AB_CASE']
HOST = os.environ['AB_MODELS_HOST']


def digest(value):
    return hashlib.sha256(value).hexdigest()




async def main():
    assert settings.postgres_url == 'postgresql+asyncpg://bench:bench-only@postgres:5432/bench'
    assert settings.qdrant_collection == 'concurrency_benchmark'
    settings.upload_dir = str(ROOT/'runs'/CASE)
    settings.upload_path.mkdir(parents=True, exist_ok=False)
    settings.pdf_preprocess_strategy = 'split_only'
    settings.chat_api_key = 'isolated-fixture-only'
    settings.chat_base_url = f'http://{HOST}:9000/v1'
    settings.chat_model = 'fixture'
    from app.services import ingestion
    service = ingestion.ingestion_service
    from app.services.vector_store import vector_store
    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(Paper)) == 0
        user = await auth_repository.create_user(session, username='ab-user', password_hash='unused')
    original_client = httpx.AsyncClient
    async with original_client() as client:
        for attempt in range(60):
            try:
                response = await client.get(f'http://{HOST}:9000/fixture/evidence')
                response.raise_for_status()
                fixtures = response.json()
                break
            except httpx.HTTPError:
                await asyncio.sleep(1)
        else:
            raise RuntimeError('Fixture server unavailable')

    class RedirectFixture(httpx.AsyncBaseTransport):
        def __init__(self):
            self.inner = httpx.AsyncHTTPTransport()

        async def handle_async_request(self, request):
            url = request.url.copy_with(scheme='http', host=HOST, port=9000)
            headers = dict(request.headers)
            headers['host'] = f'{HOST}:9000'
            proxy = httpx.Request(request.method, url, headers=headers, stream=request.stream,
                extensions=request.extensions)
            return await self.inner.handle_async_request(proxy)

        async def aclose(self):
            await self.inner.aclose()

    class FixtureClient(original_client):
        def __init__(self, *args, **kwargs):
            mounts = dict(kwargs.pop('mounts', None) or {})
            mounts['https://mineru.net'] = RedirectFixture()
            super().__init__(*args, mounts=mounts, **kwargs)
    httpx.AsyncClient = FixtureClient
    phases, errors, parsed_hashes = [], [], {}
    original_parse, original_enrich = ingestion.parse_document, ingestion.enrich_paper
    started = time.monotonic()

    async def parse(*args, **kwargs):
        entry = {'kind':'parse', 'start':time.monotonic()-started}
        phases.append(entry)
        try:
            return await original_parse(*args, **kwargs)
        except Exception:
            errors.append(traceback.format_exc())
            raise
        finally:
            entry['end'] = time.monotonic()-started

    async def enrich(paper):
        parsed_hashes[paper.paper_id] = digest(paper.full_text.encode())
        for page in range(1, 81):
            number = 0 if paper.title.endswith('0') else 1
            assert paper.full_text.count(f'AB source {number} page {page:03d}') == 1
        return await original_enrich(paper)
    ingestion.parse_document, ingestion.enrich_paper = parse, enrich
    parent = psutil.Process()
    initial = parent.memory_info().rss
    peaks = {'parent':initial, 'tree':initial, 'upload_parent':initial, 'upload_tree':initial}
    memory_samples = []
    uploading, stop = threading.Event(), threading.Event()
    uploading.set()

    def sample():
        last_saved = 0
        while not stop.is_set():
            try:
                rss = parent.memory_info().rss
                tree = rss
                for child in parent.children(recursive=True):
                    try:
                        tree += child.memory_info().rss
                    except psutil.Error:
                        pass
                peaks['parent'] = max(peaks['parent'], rss)
                peaks['tree'] = max(peaks['tree'], tree)
                if uploading.is_set():
                    peaks['upload_parent'] = max(peaks['upload_parent'], rss)
                    peaks['upload_tree'] = max(peaks['upload_tree'], tree)
                if time.monotonic()-last_saved >= 1:
                    memory_samples.append({'seconds':round(time.monotonic()-started, 3), 'rss':rss, 'tree_rss':tree})
                    last_saved = time.monotonic()
            except psutil.Error:
                pass
            stop.wait(.02)
    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    stop_worker = asyncio.Event()
    accepted = []
    from app.services.parser_resources import ParserLimits, resources
    from app.services.paper_worker import run
    limits = ParserLimits.from_settings()

    async def upload(item):
        path = ROOT/'samples'/item['name']
        assert path.stat().st_size == item['bytes']
        before = time.monotonic()
        with path.open('rb') as source:
            incoming = UploadFile(source, filename=path.name)
            upload_id = str(uuid4())
            await resources.admit(upload_id, user.id, limits)
            async with resources.upload_lease(upload_id):
                async with session_scope() as session:
                    paper, _, _ = await service.accept_upload(session, user_id=user.id,
                        filename=path.name, upload_file=incoming, upload_id=upload_id, limits=limits)
                    await resources.mark_queued(upload_id, session=session)
        assert paper.paper_id == item['sha256']
        accepted.append({'paper_id':paper.paper_id, 'upload_id':upload_id,
            'accept_seconds':round(time.monotonic()-before, 3)})

    worker = None
    report = {'case':CASE, 'fixtures':fixtures['samples'], 'transport':'rabbitmq',
        'remote_delay_seconds':fixtures['delay_seconds'], 'external_mineru':False,
        'external_models':False, 'upload_http_auth_tested':False,
        'initial_rss':initial, 'limits':limits.model_dump()}
    try:
        await asyncio.gather(*(upload(item) for item in fixtures['samples']))
        uploading.clear()
        upload_finished = time.monotonic()-started
        # Start consumers after both files are accepted, fixing the initial backlog.
        worker = asyncio.create_task(run())
        deadline = time.monotonic()+600
        completion = {}
        while len(completion) < 2:
            if worker.done():
                raise RuntimeError(f'Worker exited: {worker.exception()}')
            async with session_scope() as session:
                uploads = list((await session.scalars(select(Upload))).all())
                papers = list((await session.scalars(select(Paper))).all())
            for row in uploads:
                if row.status == 'failed':
                    raise RuntimeError(f'Ingestion failed: {row.error}')
                if row.status == 'ready':
                    completion.setdefault(row.paper_id, round(time.monotonic()-started, 3))
            if time.monotonic() > deadline:
                raise TimeoutError('Ingestion deadline exceeded')
            await asyncio.sleep(.2)
        elapsed = time.monotonic()-started
        # Let final lease release run before verifying gauges.
        await asyncio.sleep(.5)
        async with session_scope() as session:
            rows = list((await session.scalars(select(PaperChunk).order_by(PaperChunk.paper_id, PaperChunk.chunk_index))).all())
        by_paper = {}
        for row in rows:
            by_paper.setdefault(row.paper_id, []).append({'content':row.content, 'metadata':row.metadata_json})
        assert len(by_paper) == 2
        for paper_id in completion:
            async with session_scope() as session:
                hits = await vector_store.hybrid_search(session, 'neural retrieval', 3, paper_id=paper_id)
            assert hits and all(hit['paper_id'] == paper_id for hit in hits)
        async with original_client() as client:
            remote = (await client.get(f'http://{HOST}:9000/fixture/evidence')).json()
        assert len(remote['tasks']) == 8 and all(item['state'] == 'done' for item in remote['tasks'].values())
        release = None
        from app.models.parsing import ParseAdmission, ParseLease
        from app.models.task_dispatch import TaskDispatch
        async with session_scope() as session:
            released = await session.scalar(select(func.count()).select_from(ParseAdmission).where(ParseAdmission.status == 'released'))
            leases = await session.scalar(select(func.count()).select_from(ParseLease))
            dispatches = list(await session.scalars(select(TaskDispatch)))
        release = {'released':released, 'leases_remaining':leases}
        assert released == 2 and leases == 0
        assert len(dispatches) == 4 and all(row.consumed_at for row in dispatches)
        report['dispatch_wait_ms'] = [{'kind':row.kind,
            'milliseconds':round((row.consumed_at-row.created_at).total_seconds()*1000, 3)}
            for row in dispatches]
        from redis.asyncio import Redis
        async with Redis.from_url(settings.redis_url, decode_responses=True) as redis:
            report['redis_task_stream_types'] = {stream:await redis.type(stream) for stream in (
                'paper_ingestion', 'paper_parsing')}
        assert set(report['redis_task_stream_types'].values()) == {'none'}, 'Redis task fallback detected'
        from app.services.task_queue_health import broker_snapshot
        report['broker_after'] = await broker_snapshot(('paper', 'paper_parse'))
        assert not report['broker_after']['alerts']
        report.update(passed=True, elapsed_seconds=round(elapsed, 3), upload_seconds=round(upload_finished, 3),
            processing_seconds=round(elapsed-upload_finished, 3), accepted=accepted,
            completion_seconds=completion, full_text_hashes=parsed_hashes,
            chunk_counts={key:len(value) for key,value in by_paper.items()},
            chunk_payload_hashes={key:digest(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()) for key,value in by_paper.items()},
            remote=remote, release=release, phases=phases)
    except Exception as exc:
        report.update(passed=False, error=repr(exc), tracebacks=[traceback.format_exc(), *errors], phases=phases)
    finally:
        stop.set()
        sampler.join(timeout=2)
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        report.update(rss_peaks=peaks, upload_parent_rss_delta=peaks['upload_parent']-initial, memory_samples=memory_samples)
        httpx.AsyncClient = original_client
        await close_db()
        (ROOT/f'{CASE}.json').write_text(json.dumps(report, indent=2))
        print(json.dumps({key:value for key,value in report.items() if key not in {'memory_samples','remote'}}, indent=2))
    if not report.get('passed'):
        raise RuntimeError('Ingestion A/B arm failed; raw evidence retained')


if __name__ == '__main__':
    asyncio.run(main())
