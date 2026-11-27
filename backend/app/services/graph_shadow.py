"""Bounded, best-effort comparison of chunk retrieval with graph expansion."""

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from time import monotonic

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Paper, PaperChunk
from app.services.graph_retrieval import SEARCHABLE_STATUSES, expand_chunks

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Sample:
    generation: str
    limit: int
    candidates: tuple[tuple[str, str], ...]
    query: str = ""


class GraphShadow:
    def __init__(self, queue_size: int = 16):
        self.queue: asyncio.Queue[Sample] = asyncio.Queue(maxsize=queue_size)
        self.dropped = 0

    def submit(self, run_id, generation, limit, results, *, query=""):
        if (not results and not query) or limit < 2:
            return
        digest = hashlib.sha256(run_id.encode()).digest()
        if int.from_bytes(digest[:8], "big") >= settings.graph_shadow_sample_rate * (1 << 64):
            return
        sample = Sample(generation, limit, tuple(
            (row["paper_id"], row["chunk_id"]) for row in results[:limit]
        ), query[:2000])
        try:
            self.queue.put_nowait(sample)
        except asyncio.QueueFull:
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 100 == 0:
                logger.info("graph_shadow_queue_full dropped_total=%d", self.dropped)

    async def run(self):
        while True:
            sample = await self.queue.get()
            try:
                start = monotonic()
                async with asyncio.timeout(3):
                    metrics = await evaluate(sample)
                logger.info(
                    "graph_shadow generation=%s status=%s baseline=%d shadow=%d "
                    "added_chunks=%d added_papers=%d elapsed_ms=%d",
                    sample.generation, metrics["status"], metrics["baseline"],
                    metrics["shadow"], metrics["added_chunks"], metrics["added_papers"],
                    round((monotonic() - start) * 1000),
                )
            except TimeoutError:
                logger.info("graph_shadow generation=%s status=timeout", sample.generation)
            except Exception as exc:
                logger.warning("graph_shadow generation=%s status=failed error=%s",
                               sample.generation, type(exc).__name__)
            finally:
                self.queue.task_done()


async def evaluate(sample: Sample):
    async with session_scope() as session:
        chunks = await session.scalars(select(PaperChunk).join(
            Paper, Paper.paper_id == PaperChunk.paper_id,
        ).where(
            Paper.status.in_(SEARCHABLE_STATUSES),
            PaperChunk.chunk_id.in_({key for _, key in sample.candidates}),
        ))
        current = {(chunk.paper_id, chunk.chunk_id): chunk for chunk in chunks}
        baseline = [
            {"paper_id": paper_id, "chunk_id": key, "content": current[(paper_id, key)].content}
            for paper_id, key in sample.candidates if (paper_id, key) in current
        ]
        if len(baseline) != len(sample.candidates):
            return {"status": "baseline_changed", "baseline": len(sample.candidates),
                    "shadow": 0, "added_chunks": 0, "added_papers": 0}
        expanded, coverage = await expand_chunks(
            session, baseline, sample.limit, generation=sample.generation, query=sample.query,
        )
    return {
        "status": coverage["status"], "baseline": len(baseline), "shadow": len(expanded),
        "added_chunks": len({row["chunk_id"] for row in expanded} - {row["chunk_id"] for row in baseline}),
        "added_papers": len({row["paper_id"] for row in expanded} - {row["paper_id"] for row in baseline}),
    }
