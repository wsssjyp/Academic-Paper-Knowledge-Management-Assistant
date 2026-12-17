"""Preview or enrich explicitly selected papers with current research evidence."""

import argparse
import asyncio
import hashlib
import json

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Paper, PaperChunk
from app.models.paper import ParsedPaper
from app.services.graph_retrieval import SEARCHABLE_STATUSES
from app.services.graph_sync import record_paper_change
from app.services.ingestion_claim import paper_claim
from app.services.tag_extractor import extract_tags


def fingerprint(chunks):
    return [(chunk.chunk_id, chunk.chunk_index, (chunk.metadata_json or {}).get("parsing_revision"),
             hashlib.sha256(chunk.content.encode()).hexdigest()) for chunk in chunks]


def merge_records(existing, incoming, limit):
    # Preserve earlier assertions; this command never silently deletes or
    # overwrites a conflicting record. Revisions are checked before the write.
    records = {json.dumps(row, sort_keys=True, ensure_ascii=False): row for row in [*existing, *incoming]}
    if len(records) > limit:
        raise ValueError("research record budget exceeded; review the selected paper before retrying")
    return list(records.values())


async def read_source(session, paper_id):
    paper = await session.scalar(select(Paper).where(
        Paper.paper_id == paper_id, Paper.status.in_(SEARCHABLE_STATUSES),
    ))
    chunks = list(await session.scalars(select(PaperChunk).where(
        PaperChunk.paper_id == paper_id,
    ).order_by(PaperChunk.chunk_index).limit(513))) if paper else []
    if paper is None or not chunks or len(chunks) > 512:
        raise ValueError("selected paper must be searchable and have 1..512 current source chunks")
    if [chunk.chunk_index for chunk in chunks] != list(range(len(chunks))):
        raise ValueError("source chunk indices must be contiguous")
    return paper, chunks


async def enrich(paper_id, *, apply=False):
    async with session_scope() as session:
        paper, chunks = await read_source(session, paper_id)
        before = fingerprint(chunks)
        parsed = ParsedPaper(paper_id=paper_id, filename=paper.filename, title=paper.title,
                             abstract=paper.abstract, chunks=[chunk.content for chunk in chunks],
                             chunk_metadata=[chunk.metadata_json or {} for chunk in chunks])
        summary = {"paper_id": paper_id, "source_chunks": len(chunks), "applied": False,
                   "existing_relations": len(paper.research_relations or []),
                   "existing_experiments": len(paper.experiments or [])}
    if not apply:
        return summary  # Dry-run does not call any model or enqueue work.

    tags = await asyncio.to_thread(extract_tags, parsed)  # No paper lock while waiting on a model.
    relations = [row.model_dump() for row in tags.research_relations]
    experiments = [row.model_dump() for row in tags.experiments]
    if not relations and not experiments:
        return {**summary, "status": "no_new_evidence"}
    async with paper_claim(paper_id), session_scope() as session:
        current, chunks = await read_source(session, paper_id)
        if fingerprint(chunks) != before:
            raise ValueError("paper source changed during extraction; no records were written")
        merged_relations = merge_records(current.research_relations or [], relations, 64)
        merged_experiments = merge_records(current.experiments or [], experiments, 32)
        datasets = list(dict.fromkeys([*(current.datasets or []), *(row.dataset for row in tags.experiments)]))
        if (merged_relations == (current.research_relations or []) and merged_experiments == (current.experiments or [])
                and datasets == (current.datasets or [])):
            return {**summary, "status": "already_current"}
        current.research_relations = merged_relations
        current.experiments = merged_experiments
        current.datasets = datasets
        await session.flush()
        await record_paper_change(session, paper_id)
    return {**summary, "applied": True, "new_relations": len(relations), "new_experiments": len(experiments),
            "projection_queued": settings.graph_projection_enabled}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-id", action="append", required=True, help="Repeat for up to 20 explicitly selected papers")
    parser.add_argument("--apply", action="store_true", help="Call the configured model and commit current source-bound evidence")
    args = parser.parse_args()
    ids = list(dict.fromkeys(args.paper_id))
    if not 1 <= len(ids) <= 20:
        parser.error("select 1..20 paper IDs")
    async def run():
        for paper_id in ids:
            print(json.dumps(await enrich(paper_id, apply=args.apply), ensure_ascii=True))
    asyncio.run(run())


if __name__ == "__main__":
    main()
