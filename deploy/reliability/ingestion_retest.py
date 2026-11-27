"""Real PostgreSQL/Redis/worker ingestion with explicit MinerU/model fixtures."""
import asyncio
import hashlib
import io
import json
import time
import traceback
from collections import Counter
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import fitz
import httpx
from sqlalchemy import func, select, text

from performance_reliability import state
from app.config import settings
from app.db import close_db, session_scope
from app.models.orm import PaperChunk
from app.models.parsing import ParseAdmission, ParseBatch, ParseLease
from app.models.task_dispatch import IngestionJob
from app.services.ingestion import ingestion_service
from app.services.paper_worker import run as paper_worker
from app.services.parser_resources import ParserLimits, resources
from app.services.vector_store import vector_store


async def main():
    assert settings.postgres_url == 'postgresql+asyncpg://bench:bench-only@postgres:5432/bench'
    assert settings.qdrant_collection == 'concurrency_benchmark'
    fixture = await state()
    label = uuid4().hex[:12]
    settings.upload_dir = f'/tmp/ingestion-retest-{label}'
    settings.mineru_max_pages = 2  # Three-page fixtures produce two bounded batches each.
    settings.pdf_preprocess_strategy = 'split_only'
    settings.chat_api_key = 'isolated-fixture-only'
    settings.chat_base_url = 'http://paper-rag-retest-20261105-model-fixture:9000/v1'
    settings.chat_model = 'fixture'
    # Keep production admission/process/remote quotas and Redis submission/poll rates.
    limits = ParserLimits.from_settings()
    directory = settings.upload_path
    directory.mkdir(parents=True)
    submissions, poll_counts, uploaded = [], Counter(), set()
    all_submitted = asyncio.Event()
    started = time.monotonic()
    async def mineru(request):
        if request.method == 'POST':
            task = f'fixture-task-{len(submissions)}'
            submissions.append({'task_id':task, 'at_seconds':round(time.monotonic()-started, 3)})
            if len(submissions) == 4:
                all_submitted.set()
            # Hold every submission until both files have consumers in flight.
            await asyncio.wait_for(all_submitted.wait(), timeout=90)
            return httpx.Response(200, json={'code':0, 'data':{'task_id':task,
                'file_url':f'https://mineru.net/input/{task}'}})
        if request.method == 'PUT':
            assert len(request.content) <= limits.batch_pdf_bytes
            uploaded.add(request.url.path.rsplit('/', 1)[-1])
            return httpx.Response(200)
        if '/agent/parse/' in request.url.path:
            task = request.url.path.rsplit('/', 1)[-1]
            poll_counts[task] += 1
            if task not in uploaded:
                return httpx.Response(200, json={'code':0, 'data':{'state':'waiting-file'}})
            return httpx.Response(200, json={'code':0, 'data':{'state':'done',
                'markdown_url':f'https://mineru.net/output/{task}.md'}})
        return httpx.Response(200, text=f'# Method\n\nSynthetic neural retrieval source {request.url.path}.\n\n'
            'The method combines dense vectors and sparse lexical evidence.\n\n'
            '# Results\n\nThe concurrency fixture checks persistent batching and citable chunks.\n')
    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(mineru)
    class FixtureClient(original_client):
        def __init__(self, *args, **kwargs):
            mounts = dict(kwargs.pop('mounts', None) or {})
            mounts['https://mineru.net'] = transport
            super().__init__(*args, mounts=mounts, **kwargs)
    httpx.AsyncClient = FixtureClient
    failures = []
    original_stages = ingestion_service._run_stages
    async def audited_stages(*args, **kwargs):
        try:
            return await original_stages(*args, **kwargs)
        except Exception:
            failures.append(traceback.format_exc())
            raise
    ingestion_service._run_stages = audited_stages
    peaks, samples = Counter(), []
    async def observe():
        while True:
            async with session_scope() as session:
                rows = (await session.execute(select(ParseLease.kind, func.count())
                    .where(ParseLease.expires_at > func.now()).group_by(ParseLease.kind))).all()
            sample = dict(rows)
            for kind, count in sample.items():
                peaks[kind] = max(peaks[kind], count)
            samples.append({'at_seconds':round(time.monotonic()-started, 3), 'leases':sample})
            await asyncio.sleep(.1)
    monitor = asyncio.create_task(observe())
    worker = asyncio.create_task(paper_worker())
    upload_ids, paper_ids = [], []
    async def upload(number):
        doc = fitz.open()
        for page in range(3):
            doc.new_page().insert_text((40, 40), f'Concurrent fixture {number} page {page+1} {label}')
        doc.set_metadata({'title':f'Concurrency fixture {number} {label}'})
        source = directory/f'fixture-{number}.pdf'
        doc.save(source)
        doc.close()
        content = source.read_bytes()  # Tiny generated fixture, not a production upload read.
        upload_id = str(uuid4())
        await resources.admit(upload_id, fixture['user'], limits)
        async with resources.upload_lease(upload_id):
            async with session_scope() as session:
                paper, _, _ = await ingestion_service.accept_upload(session, user_id=fixture['user'],
                    filename=f'fixture-{number}.pdf', upload_id=upload_id, limits=limits, content=content)
                await resources.mark_queued(upload_id, session=session)
        upload_ids.append(upload_id)
        paper_ids.append(paper.paper_id)
    report = {'mode':'controlled_ingestion_with_real_postgres_redis_qdrant_workers',
        'external_mineru_tested':False, 'external_models_tested':False,
        'upload_http_auth_tested':False, 'limits':limits.model_dump(),
        'started_at_utc':datetime.now(timezone.utc).isoformat()}
    try:
        await asyncio.gather(upload(1), upload(2))
        deadline = time.monotonic() + 180
        while True:
            async with session_scope() as session:
                jobs = list((await session.scalars(select(IngestionJob).where(IngestionJob.upload_id.in_(upload_ids)))).all())
            statuses = {job.upload_id:{'stage':job.stage, 'status':job.status, 'error_code':job.error_code} for job in jobs}
            if any(job.status == 'failed' for job in jobs):
                raise RuntimeError(f'Ingestion failed: {statuses}')
            if len(jobs) == 2 and all(job.status == 'ready' for job in jobs):
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f'Ingestion did not complete: {statuses}')
            await asyncio.sleep(.25)
        async with session_scope() as session:
            batches = list((await session.scalars(select(ParseBatch).where(ParseBatch.upload_id.in_(upload_ids)))).all())
            chunks = (await session.execute(select(PaperChunk.paper_id, func.count()).where(
                PaperChunk.paper_id.in_(paper_ids)).group_by(PaperChunk.paper_id))).all()
        for paper_id in paper_ids:
            async with session_scope() as session:
                hits = await vector_store.hybrid_search(session, 'synthetic neural retrieval', 2, paper_id=paper_id)
            assert hits and all(hit['paper_id'] == paper_id for hit in hits)
        assert peaks['document'] == 2 and peaks['remote'] == 4
        assert len(batches) == 4 and all(batch.state == 'done' for batch in batches)
        assert len(chunks) == 2 and all(count > 0 for _, count in chunks)
        report.update(passed=True, jobs=statuses, lease_peaks=dict(peaks), submissions=submissions,
            batch_states=[{'ordinal':b.ordinal, 'state':b.state} for b in batches],
            chunks_by_paper=dict(chunks), uploaded_batches=len(uploaded), source_pdf_pages_each=3, source_pdf_bytes=[
                path.stat().st_size for path in directory.glob('fixture-*.pdf')],
            elapsed_seconds=round(time.monotonic()-started, 3), samples=samples,
            note='MinerU transport holds POST responses until four calls overlap; model responses are deterministic.')
    except Exception as exc:
        report.update(passed=False, error_type=type(exc).__name__, error=str(exc),
            lease_peaks=dict(peaks), submissions=submissions, samples=samples, stage_failures=failures)
    finally:
        worker.cancel()
        monitor.cancel()
        await asyncio.gather(worker, monitor, return_exceptions=True)
        httpx.AsyncClient = original_client
        ingestion_service._run_stages = original_stages
        await close_db()
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
