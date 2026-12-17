"""Inventory/import unfinished parsers during a stopped-consumer cutover.

Default is read-only. --import-stopped-workers requires all paper consumers and
new uploads to be stopped. No remote task is created or PDF reparsed here.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from sqlalchemy import select, update

from app.config import settings
from app.db import close_db, session_scope
from app.models.orm import Paper, Upload, utcnow
from app.models.task_dispatch import IngestionJob, TaskDispatch
from app.services.ingestion_claim import paper_claim
from app.services.mineru import PostgresBatchStore, _save
from app.services.parser import compute_file_hash
from app.services.parser_resources import ParserLimits, ParserResourceError, resources
from app.services.task_dispatch import schedule


def read_manifest(paper_id: str, file_hash: str) -> tuple[Path, dict] | None:
    if paper_id != file_hash or len(file_hash) != 64 or any(c not in '0123456789abcdef' for c in file_hash):
        raise ValueError('Legacy paper identity is not an original SHA-256')
    root = settings.upload_path / 'parsed' / paper_id
    manifest = root / 'manifest.json'
    if not manifest.exists():
        return None
    if manifest.is_symlink() or root.is_symlink() or manifest.stat().st_size > 4 * 1024**2:
        raise ValueError('Invalid or oversized legacy manifest')
    with manifest.open('rb') as handle:
        data = handle.read(4 * 1024**2 + 1)
    if len(data) > 4 * 1024**2:
        raise ValueError('Oversized legacy manifest')
    state = json.loads(data)
    if state.get('original_hash') != file_hash or state.get('version', 1) not in (1, 2):
        raise ValueError('Legacy manifest identity/version mismatch')
    batches = state.get('batches', [])
    # Bound metadata independently of potentially changed current PDF limits.
    if len(batches) > 1024:
        raise ValueError('Legacy batch inventory exceeds supported limit')
    next_page = 1
    for ordinal, batch in enumerate(batches):
        if (batch.get('ordinal') != ordinal or batch.get('start_page') != next_page
                or batch.get('end_page', 0) < next_page
                or Path(batch['filename']).name != batch['filename']):
            raise ValueError('Legacy batch inventory is not contiguous')
        next_page = batch['end_page'] + 1
    return manifest, state


async def run(apply: bool) -> dict:
    async with session_scope() as session:
        rows = (await session.execute(select(Upload.id, Upload.user_id, Upload.paper_id,
            Upload.file_path, Paper.file_hash).join(Paper, Paper.paper_id == Upload.paper_id)
            .outerjoin(IngestionJob, IngestionJob.upload_id == Upload.id).where(
                Upload.status.in_(['queued', 'processing']) | IngestionJob.error_code.in_(
                    ['mineru_submission_unknown', 'mineru_remote_unresolved']))
            .order_by(Upload.created_at, Upload.id))).all()
    report = {'mode':'import_stopped_workers' if apply else 'inventory',
              'unfinished':len(rows), 'remote_facts':0, 'unknown_submissions':0,
              'admitted':0, 'deferred':0}
    inventories = []
    # Register ALL old remote facts first, including capacity-deferred documents.
    # This prevents new submissions stealing slots from pre-existing remote work.
    for upload_id, user_id, paper_id, source, file_hash in rows:
        async with paper_claim(paper_id, wait=False) as claimed:
            if not claimed:
                raise RuntimeError('Paper consumer still active; stop consumers before cutover')
            inventory = await asyncio.to_thread(read_manifest, paper_id, file_hash)
            if inventory:
                manifest, state = inventory
                revision = state.setdefault('revision', hashlib.sha256(
                    (file_hash + state['strategy']).encode()).hexdigest()[:24])
                store = PostgresBatchStore(upload_id, revision)
                for batch in state.get('batches', []):
                    if apply:
                        persisted = await store.load(batch)
                        # PostgreSQL wins when the filesystem snapshot is older.
                        batch.update(persisted)
                        await store.save(batch)
                    unresolved = batch.get('state') not in {'done', 'failed'} and (
                        batch.get('task_id') or batch.get('state') == 'submission_unknown')
                    if unresolved:
                        report['remote_facts'] += 1
                        report['unknown_submissions'] += int(batch.get('state') == 'submission_unknown' and not batch.get('task_id'))
                        if apply:
                            await resources.adopt_remote_batch(f"{upload_id}:{revision}:{batch['ordinal']}")
                if apply:
                    # Keep v1 until the parser validates/normalizes text checksums.
                    await asyncio.to_thread(_save, manifest, state)
            inventories.append((upload_id, user_id, paper_id, source, file_hash))
    if apply:
        for upload_id, user_id, paper_id, source, file_hash in inventories:
            async with paper_claim(paper_id, wait=False) as claimed:
                if not claimed:
                    raise RuntimeError('Paper consumer became active during cutover')
                if not Path(source).is_file() or await asyncio.to_thread(compute_file_hash, Path(source)) != file_hash:
                    raise ValueError('Original PDF missing or changed; preserve evidence for explicit repair')
                try:
                    await resources.adopt_existing(upload_id, user_id, ParserLimits.from_settings())
                except ParserResourceError as exc:
                    if exc.status_code not in (429, 507):
                        raise
                    report['deferred'] += 1
                    continue
                async with session_scope() as session:
                    job = await session.get(IngestionJob, upload_id)
                    if job is None:
                        job = IngestionJob(upload_id=upload_id, stage='parse')
                        session.add(job)
                    job.status, job.next_at = 'queued', utcnow()
                    # Retire old delivery records and recreate the correct route.
                    await session.execute(update(TaskDispatch).where(
                        TaskDispatch.target_id == upload_id,
                        TaskDispatch.kind.in_(['paper', 'paper_parse']),
                        TaskDispatch.consumed_at.is_(None)).values(consumed_at=utcnow()))
                    await schedule(session, 'paper_parse' if job.stage == 'parse' else 'paper', upload_id)
                report['admitted'] += 1
    return report


async def main(apply):
    try:
        print(json.dumps(await run(apply), indent=2))
    finally:
        await close_db()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--import-stopped-workers', action='store_true')
    args = parser.parse_args()
    asyncio.run(main(args.import_stopped_workers))
