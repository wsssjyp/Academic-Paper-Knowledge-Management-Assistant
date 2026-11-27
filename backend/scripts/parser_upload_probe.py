"""Exercise the real multipart/copy/spawn upload path with explicit SQL fakes.

This is an offline memory probe, not authentication or PostgreSQL acceptance.
Run from backend: python -m scripts.parser_upload_probe --source <pdf> --output <empty-directory>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import psutil

from scripts.parser_memory_probe import OfflineCapacity


async def probe(source: Path, output: Path) -> dict:
    from starlette.requests import Request
    from app.api import papers
    from app.config import settings
    from app.services import ingestion, pdf_process
    from app.services.parser_resources import resources
    from contextlib import asynccontextmanager

    output.mkdir(parents=True, exist_ok=False)
    boundary = b'parser-memory-probe-20261105'
    prefix = b'--' + boundary + b'\r\nContent-Disposition: form-data; name="file"; filename="probe.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
    suffix = b'\r\n--' + boundary + b'--\r\n'
    count, phase = 0, 0
    handle = source.open('rb')

    async def receive():
        nonlocal phase, count
        if phase == 0:
            phase = 1
            return {'type':'http.request', 'body':prefix, 'more_body':True}
        if phase == 1:
            data = await asyncio.to_thread(handle.read, 1024**2)
            if data:
                count += len(data)
                return {'type':'http.request', 'body':data, 'more_body':True}
            phase = 2
            return {'type':'http.request', 'body':suffix, 'more_body':False}
        return {'type':'http.disconnect'}

    request = Request({'type':'http', 'method':'POST', 'path':'/api/v2/papers/upload',
        'headers':[(b'content-type', b'multipart/form-data; boundary=' + boundary),
                   (b'content-length', str(len(prefix)+source.stat().st_size+len(suffix)).encode())]}, receive)
    repository = SimpleNamespace(find_by_dedup=AsyncMock(return_value=None), upsert_paper=AsyncMock(),
        create_upload=AsyncMock(), update_upload=AsyncMock())
    service = ingestion.IngestionService(papers=repository, vectors=object())
    session = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock(), add=lambda _: None)
    real_pdf = pdf_process.run_pdf
    async def inspect(operation, path, **kwargs):
        return await real_pdf(operation, path, resources=OfflineCapacity(), **kwargs)
    @asynccontextmanager
    async def upload_lease(*args):
        yield

    parent = psutil.Process()
    initial = peak = parent.memory_info().rss
    tree_peak = initial
    stop = asyncio.Event()
    async def sample():
        nonlocal peak, tree_peak
        while not stop.is_set():
            rss = parent.memory_info().rss
            total = rss
            for child in parent.children(recursive=True):
                try:
                    total += child.memory_info().rss
                except psutil.Error:
                    pass
            peak, tree_peak = max(peak, rss), max(tree_peak, total)
            await asyncio.sleep(.02)
    sampling = asyncio.create_task(sample())
    started = time.monotonic()
    try:
        with patch.object(settings, 'upload_dir', str(output)), \
             patch.object(papers, 'ingestion_service', service), \
             patch.object(ingestion, 'schedule', AsyncMock()), \
             patch.object(pdf_process, 'run_pdf', inspect), \
             patch.object(resources, 'admit', AsyncMock()), \
             patch.object(resources, 'mark_queued', AsyncMock()), \
             patch.object(resources, 'release', AsyncMock()), \
             patch.object(resources, 'upload_lease', upload_lease):
            result = await papers.upload_paper(request, session, SimpleNamespace(id='offline-user'))
    finally:
        handle.close()
        stop.set()
        await sampling
    original = output / (result.upload_id + '.pdf')
    assert original.stat().st_size == count == source.stat().st_size
    assert not list(output.rglob('*.part'))
    assert not list((output/'.tmp').iterdir())
    return {'mode':'offline_multipart_upload_with_sql_fakes', 'authenticated_http_tested':False,
        'postgres_tested':False, 'remote_parser_tested':False, 'source_bytes':count,
        'paper_id':result.paper_id, 'status':result.status, 'io_chunk_bytes':1024**2,
        'elapsed_seconds':round(time.monotonic()-started, 3), 'parent_initial_rss':initial,
        'parent_peak_rss':peak, 'parent_rss_delta':peak-initial, 'process_tree_peak_rss':tree_peak,
        'temporary_files_clean':True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(probe(args.source.resolve(), args.output.resolve()))
    (args.output/'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
