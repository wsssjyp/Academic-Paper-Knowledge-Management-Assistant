"""Opt-in GraphRAG concurrency and failure checks against disposable services."""

import asyncio
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_projection import rebuild
from app.maintenance.graph_reconcile import reconcile
from app.models.orm import Paper
from app.models.task_dispatch import TaskDispatch
from app.repositories.paper import paper_repository
from app.services.graph_retrieval import driver, expand_chunks
from app.services.graph_sync import handle_projection, record_paper_change
from app.services.task_dispatch import GRAPH, broker, consume, publish_due
from app.services.vector_store import vector_store
from test_graph_acceptance_live import fixture_paper, wait_for_projection

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("PHASE27_FAULT_LIVE") != "1", reason="Disposable fault-test services required"),
]
PAPERS = 32
REQUESTS_PER_LOAD = 20
NEO_CONTAINER = "phase27-fault-neo"

# This subprocess terminates after Neo4j commits and before SQL consumption or
# RabbitMQ acknowledge. Its marker tells the parent when to terminate it.
CRASH_WORKER = """
import asyncio
import sys
from pathlib import Path
from app.services import graph_sync
from app.services.task_dispatch import GRAPH, consume
real_project = graph_sync.project_current_paper
async def project_then_wait(graph, paper_id):
    await real_project(graph, paper_id)
    Path(sys.argv[1]).write_text(paper_id, encoding="utf-8")
    await asyncio.Event().wait()
graph_sync.project_current_paper = project_then_wait
asyncio.run(consume(GRAPH.kind, graph_sync.handle_projection, stop_event=asyncio.Event(), route=GRAPH))
"""


def p95(values):
    return round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 2)


async def dispatches(paper_id=None):
    async with session_scope() as session:
        query = select(TaskDispatch).where(TaskDispatch.kind == GRAPH.kind)
        if paper_id is not None:
            query = query.where(TaskDispatch.target_id == paper_id)
        return list(await session.scalars(query.order_by(TaskDispatch.created_at)))


async def retrieval_run(concurrency):
    slots = asyncio.Semaphore(concurrency)

    async def sample(index):
        async with slots:
            start = monotonic()
            async with session_scope() as session:
                base = await vector_store.hybrid_search(session, f"SQuAD F1 Model{index % PAPERS:02d}", 4)
                graph_start = monotonic()
                rows, coverage = await expand_chunks(session, base, 4, generation="legacy")
            end = monotonic()
            assert base and rows
            return {"total_ms": (end - start) * 1000, "graph_ms": (end - graph_start) * 1000,
                    "status": coverage["status"]}

    rows = await asyncio.gather(*(sample(index) for index in range(REQUESTS_PER_LOAD)))
    return {
        "requests": len(rows), "p95_ms": p95([row["total_ms"] for row in rows]),
        "graph_p95_ms": p95([row["graph_ms"] for row in rows]),
        "degraded": sum(row["status"] == "graph_unavailable" for row in rows),
        "samples": rows,
    }


async def graph_count(paper_id):
    async with driver() as graph:
        rows, _, _ = await graph.execute_query(
            "MATCH (p:ResearchPaper {id:$id}) "
            "OPTIONAL MATCH (p)<-[:FROM_PAPER]-(:ResearchEvidence)<-[:SUPPORTED_BY]-(c:ResearchClaim) "
            "RETURN count(DISTINCT p) AS papers, count(c) AS claims",
            id=paper_id, database_=settings.neo4j_database,
        )
    return dict(rows[0])


def docker(action):
    subprocess.run([os.environ["PHASE27_FAULT_DOCKER"], action, NEO_CONTAINER],
                   check=True, capture_output=True, timeout=20)


async def test_graph_concurrency_outage_and_worker_redelivery(monkeypatch, tmp_path):
    assert settings.postgres_url.endswith("/phase27_test")
    assert settings.qdrant_collection == "phase27_fault"
    assert settings.neo4j_password == "phase27-local"
    assert settings.graph_read_generation == "legacy" and settings.graph_mirror_generation is None
    assert settings.effective_graph_rag_mode == "on"
    command = os.environ["PHASE27_FAULT_DOCKER"]
    mapping = subprocess.check_output([command, "port", NEO_CONTAINER, "7687/tcp"], text=True).strip()
    assert settings.neo4j_uri == f"bolt://{mapping}", "pause must target the isolated test container"
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    async def embeddings(texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(vector_store, "_embed_texts", embeddings)
    await rebuild("", 1, True, generation="legacy")
    channel = await broker.channel()
    try:
        await broker.topology(channel, GRAPH)
    finally:
        await channel.close()
    stop = asyncio.Event()
    worker = asyncio.create_task(consume(GRAPH.kind, handle_projection, stop_event=stop, route=GRAPH))
    report = {"papers": PAPERS, "embedding": "fixed test vectors", "load": {}}
    try:
        papers = [fixture_paper(f"load-{index:02d}", f"Model{index:02d}", "Baseline", str(51 + index))
                  for index in range(PAPERS)]
        for paper in papers:
            async with session_scope() as session:
                await paper_repository.upsert_paper(session, paper)
                await paper_repository.replace_chunks(session, paper)
            async with session_scope() as session:
                await vector_store.index_paper(session, paper)
        async with session_scope() as session:
            for paper in papers:
                await record_paper_change(session, paper.paper_id)
        report["sync_initial_backlog"] = len(await dispatches())
        await wait_for_projection()
        batch = await dispatches()
        assert len(batch) == PAPERS and all(row.consumed_at and not row.execution_attempts for row in batch)
        report["sync_p95_ms"] = p95([(row.consumed_at - row.created_at).total_seconds() * 1000 for row in batch])
        # Prime connection-independent query plans before measuring both loads.
        async with session_scope() as session:
            baseline = await vector_store.hybrid_search(session, "SQuAD F1", 4)
            await expand_chunks(session, baseline, 4, generation="legacy")
        for concurrency in (1, 5):
            report["load"][str(concurrency)] = await retrieval_run(concurrency)

        docker("pause")
        try:
            start = monotonic()
            async with session_scope() as session:
                result, coverage = await expand_chunks(session, baseline, 4, generation="legacy")
            assert result == baseline and coverage["status"] == "graph_unavailable"
            report["outage_read_fallback_ms"] = round((monotonic() - start) * 1000)
            async with session_scope() as session:
                paper = await session.get(Paper, "load-00")
                paper.directions = ["Recovery check"]
                await record_paper_change(session, paper.paper_id)
            async with asyncio.timeout(25):
                while not any(row.execution_attempts for row in await dispatches("load-00")):
                    await publish_due(kinds=(GRAPH.kind,))
                    await asyncio.sleep(0.2)
            retries = await dispatches("load-00")
            assert any(row.execution_attempts == 1 and row.consumed_at is None for row in retries)
            report["outage_retry_recorded"] = True
        finally:
            docker("unpause")
        start = monotonic()
        await wait_for_projection()
        report["outage_recovery_ms"] = round((monotonic() - start) * 1000)
        assert (await reconcile("postgres", "", PAPERS, generation="legacy"))["repairs"] == {}

        stop.set()
        await asyncio.wait_for(worker, 10)
        crash_paper = fixture_paper("crash-window", "CrashModel", "Baseline", "90")
        async with session_scope() as session:
            await paper_repository.upsert_paper(session, crash_paper)
            await paper_repository.replace_chunks(session, crash_paper)
            await record_paper_change(session, crash_paper.paper_id)
        marker = tmp_path / "after-neo4j"
        process = subprocess.Popen([sys.executable, "-c", CRASH_WORKER, str(marker)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            await publish_due(kinds=(GRAPH.kind,))
            async with asyncio.timeout(25):
                while not marker.exists():
                    assert process.poll() is None, "worker exited before the crash window"
                    await asyncio.sleep(0.1)
            intent, = await dispatches(crash_paper.paper_id)
            assert intent.consumed_at is None
            assert await graph_count(crash_paper.paper_id) == {"papers": 1, "claims": 1}
        finally:
            if process.poll() is None:
                process.kill()
            await asyncio.to_thread(process.wait, 10)
        stop = asyncio.Event()
        worker = asyncio.create_task(consume(GRAPH.kind, handle_projection, stop_event=stop, route=GRAPH))
        start = monotonic()
        # Wait for RabbitMQ redelivery without republishing the SQL outbox.
        async with asyncio.timeout(20):
            while (await dispatches(crash_paper.paper_id))[0].consumed_at is None:
                await asyncio.sleep(0.2)
        completed, = await dispatches(crash_paper.paper_id)
        assert completed.id == intent.id
        report["crash_recovery_ms"] = round((monotonic() - start) * 1000)
        report["crash_projection"] = await graph_count(crash_paper.paper_id)
        assert report["crash_projection"] == {"papers": 1, "claims": 1}
        assert (await reconcile("postgres", "", PAPERS + 1, generation="legacy"))["repairs"] == {}
        report["final_outbox_pending"] = sum(row.consumed_at is None for row in await dispatches())
        assert report["final_outbox_pending"] == 0
        report["target_met"] = report["sync_p95_ms"] <= 60000 and all(
            item["p95_ms"] <= 3000 and item["graph_p95_ms"] <= 1500 and item["degraded"] == 0
            for item in report["load"].values()
        )
        Path(os.environ["PHASE27_FAULT_REPORT"]).write_text(
            json.dumps(report, indent=2), encoding="utf-8",
        )
    finally:
        stop.set()
        await asyncio.wait_for(worker, 10)
        await broker.close()
        await close_db()
