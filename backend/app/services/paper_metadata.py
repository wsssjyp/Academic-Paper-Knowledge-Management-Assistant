"""Bounded, backed-up metadata repair without changing paper or vector identities."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from qdrant_client.http import models as qm

from app.models.orm import Paper
from app.db import await_db_cleanup
from app.repositories.paper import paper_repository
from app.services.parser import compute_dedup_key, parse_pdf

FIELDS = ("title", "authors", "year", "arxiv_id")


def _save_backup(path: Path, value: dict, *, exclusive: bool = False) -> None:
    with path.open("x" if exclusive else "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


async def repair_paper_metadata(
    factory, client, collection: str, upload_root: Path, paper_id: str,
    *, apply: bool = False, backup_path: Path | None = None,
) -> dict:
    # Once an apply starts, drain the complete SQL/external-write transaction
    # (including compensation) before honoring cancellation. Cancelling a
    # to_thread await alone would leave its Qdrant write running in the background.
    operation = _repair_paper_metadata(factory, client, collection, upload_root, paper_id,
                                      apply=apply, backup_path=backup_path)
    return await await_db_cleanup(operation) if apply else await operation


async def _repair_paper_metadata(
    factory, client, collection: str, upload_root: Path, paper_id: str,
    *, apply: bool = False, backup_path: Path | None = None,
) -> dict:
    """Run once in its own SQL transaction; dry-run unless explicitly applied.

    Only metadata payload keys change. Chunk text, IDs, dense/sparse vectors,
    tags, relations, citations and BM25 documents retain their current identity.
    A backup precedes any write, and external payloads are restored if SQL fails.
    """
    if apply and backup_path is None:
        raise ValueError("An explicit backup path is required for apply")
    snapshot = []
    external_started = False
    backup = None
    query = qm.Filter(must=[qm.FieldCondition(key="paper_id", match=qm.MatchValue(value=paper_id))])

    def points():
        found, offset = [], None
        while True:
            batch, offset = client.scroll(collection_name=collection, scroll_filter=query,
                                          offset=offset, limit=256, with_payload=True, with_vectors=False)
            found.extend(batch)
            if offset is None:
                return found

    try:
        async with factory() as session:
            async with session.begin():
                paper = await session.get(Paper, paper_id, with_for_update=True)
                if paper is None:
                    raise ValueError("Paper not found")
                if paper.status != "ready":
                    raise ValueError("Only ready papers can be repaired; wait for ingestion to finish")
                root = upload_root.resolve()
                source = (root / paper.filename).resolve()
                if not source.is_relative_to(root) or not source.is_file():
                    raise ValueError("Original PDF is not inside the upload directory")
                parsed = await asyncio.to_thread(parse_pdf, source)
                if not paper.file_hash or paper.file_hash != parsed.file_hash:
                    raise ValueError("Original PDF hash does not match the stored paper")
                if parsed.title == "Unknown":
                    raise ValueError("No reliable title could be extracted")
                before = {key: getattr(paper, key) for key in (*FIELDS, "dedup_key")}
                after = {
                    "title": parsed.title, "authors": parsed.authors or paper.authors,
                    "year": parsed.year if parsed.year is not None else paper.year,
                    "arxiv_id": parsed.arxiv_id or paper.arxiv_id,
                }
                after["dedup_key"] = compute_dedup_key(after["arxiv_id"], after["title"],
                                                      next(iter(after["authors"]), None), after["year"])
                duplicate = await paper_repository.find_by_dedup(session, after["dedup_key"])
                if duplicate is not None and duplicate.paper_id != paper_id:
                    raise ValueError("Corrected metadata conflicts with another paper; manual reconciliation required")
                if client.collection_exists(collection):
                    snapshot = await asyncio.to_thread(points)
                # A ready indexed paper must not silently lose its retrieval identity.
                if not snapshot:
                    raise ValueError("No indexed points found; reconcile the index before metadata repair")
                report = {"paper_id": paper_id, "before": before, "after": after,
                          "point_count": len(snapshot), "changed": before != after, "applied": False}
                if not apply or not report["changed"]:
                    return report
                backup = {**report, "status": "prepared", "file_hash": parsed.file_hash,
                          "created_at": datetime.now(timezone.utc).isoformat(),
                          "vector_metadata": [
                              {"id": str(point.id), "payload": {k: (point.payload or {})[k] for k in FIELDS if k in (point.payload or {})},
                               "missing": [k for k in FIELDS if k not in (point.payload or {})]}
                              for point in snapshot]}
                _save_backup(backup_path, backup, exclusive=True)
                external_started = True
                await asyncio.to_thread(client.set_payload, collection_name=collection,
                                        payload={key: after[key] for key in FIELDS}, points=query, wait=True)
                verified = await asyncio.to_thread(points)
                if {str(p.id) for p in verified} != {str(p.id) for p in snapshot} or any(
                    any((point.payload or {}).get(key) != after[key] for key in FIELDS) for point in verified
                ):
                    raise RuntimeError("Vector metadata verification failed")
                for key, value in after.items():
                    setattr(paper, key, value)
                await session.flush()
    except Exception:
        if external_started and backup is not None:
            try:
                for point in snapshot:
                    payload = point.payload or {}
                    await asyncio.to_thread(client.set_payload, collection_name=collection,
                                            payload={key: payload[key] for key in FIELDS if key in payload}, points=[point.id], wait=True)
                    missing = [key for key in FIELDS if key not in payload]
                    if missing:
                        await asyncio.to_thread(client.delete_payload, collection_name=collection,
                                                keys=missing, points=[point.id], wait=True)
                restored = {str(point.id): point.payload or {} for point in await asyncio.to_thread(points)}
                if set(restored) != {str(point.id) for point in snapshot} or any(
                    any((key in restored[str(point.id)]) != (key in (point.payload or {})) or
                        restored[str(point.id)].get(key) != (point.payload or {}).get(key) for key in FIELDS)
                    for point in snapshot
                ):
                    raise RuntimeError("Restored metadata requires reconciliation")
                backup["status"] = "rolled_back"
            except Exception:
                backup["status"] = "reconciliation_required"
            _save_backup(backup_path, backup)
        raise
    report["applied"] = True
    backup.update(status="completed", applied=True)
    _save_backup(backup_path, backup)
    return report
