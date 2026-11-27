"""Opt-in phase 27 integration against disposable services."""

import asyncio
import os

import pytest
from sqlalchemy import func, select

from app.agent.mcp.client import MCPClientManager
from app.agent.state.definitions import RunEvent
from app.agent.state.lifecycle import transition_run
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_projection import rebuild
from app.maintenance.graph_reconcile import reconcile
from app.maintenance.graph_release import run as release, verify_generation
from app.mcp_tools.arguments import ChunkSearchArgs, GraphQueryArgs
from app.models.orm import Thread, User
from app.models.paper import ExperimentRecord, ParsedPaper, TagSet
from app.models.task_dispatch import TaskDispatch
from app.repositories.conversation import conversation_repository
from app.repositories.paper import paper_repository
from app.services.graph_sync import handle_projection, record_paper_change
from app.services.task_dispatch import GRAPH, broker, consume, publish_due
from app.services.vector_store import vector_store
from test_mcp_protocol import running_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("PHASE27_LIVE") != "1", reason="Disposable services required"),
]


def fixture_paper(key, method, baseline, score):
    claim = f"{method} improves on {baseline} by reducing validation error."
    experiment = (
        f"{method} reports F1 {score} points on SQuAD version 2.0 for question answering "
        "on the validation split with five seeds."
    )
    return ParsedPaper(
        paper_id=key, filename=f"{key}.pdf", title=method, dedup_key=key, file_hash=key,
        chunks=[f"{claim} {experiment}"], tags=TagSet(
            proposed_methods=[method], datasets=["SQuAD"],
            method_improvements=[{
                "improved_method": method, "baseline_method": baseline, "evidence_quote": claim,
            }],
            experiments=[ExperimentRecord(
                method=method, dataset="SQuAD", metric="F1", value=score, unit="points",
                task="question answering", dataset_version="2.0", split="validation",
                protocol="five seeds", evidence_quote=experiment,
            )],
        ),
    )


async def wait_for_projection():
    # A cold first projection can use its 10s budget and then enter a 10s
    # persistent retry. The harness must allow that recovery before declaring
    # the queue broken; production retry/time limits remain unchanged.
    async with asyncio.timeout(60):
        while True:
            async with session_scope() as session:
                remaining = await session.scalar(select(func.count()).select_from(TaskDispatch).where(
                    TaskDispatch.kind == GRAPH.kind, TaskDispatch.consumed_at.is_(None),
                ))
            if not remaining:
                return
            await publish_due(kinds=(GRAPH.kind,))
            await asyncio.sleep(0.2)


async def test_live_graph_publication_and_mcp(monkeypatch, tmp_path):
    assert settings.postgres_url.endswith("/phase27_test"), "use a disposable phase27_test database"
    assert settings.qdrant_collection == "phase27_acceptance", "use a disposable collection"
    assert settings.neo4j_password == "phase27-local", "use the disposable Neo4j instance"
    monkeypatch.setattr(settings, "graph_rag_mode", "on")
    monkeypatch.setattr(settings, "graph_read_generation", "legacy")
    monkeypatch.setattr(settings, "graph_mirror_generation", "candidate")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    async def fixture_embeddings(texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    # The embedding provider is substituted. The Qdrant service, named vectors,
    # Postgres BM25 repository and HTTP MCP transport are real.
    monkeypatch.setattr(vector_store, "_embed_texts", fixture_embeddings)
    for generation in ("legacy", "candidate"):
        await rebuild("", 1, True, generation=generation)

    stop = asyncio.Event()
    channel = await broker.channel()
    try:
        await broker.topology(channel, GRAPH)
    finally:
        await channel.close()
    worker = asyncio.create_task(consume(GRAPH.kind, handle_projection, stop_event=stop, route=GRAPH))
    try:
        papers = [fixture_paper("p-new", "Method C", "Method B", "92"),
                  fixture_paper("p-base", "Method B", "Method A", "90")]
        async with session_scope() as session:
            for paper in papers:
                await paper_repository.upsert_paper(session, paper)
                await paper_repository.replace_chunks(session, paper)
                await record_paper_change(session, paper.paper_id)
        for paper in papers:
            async with session_scope() as session:
                await vector_store.index_paper(session, paper)
        await wait_for_projection()

        async with session_scope() as session:
            session.add(User(id="phase27-user"))
            await session.flush()
            session.add(Thread(id="phase27-thread", user_id="phase27-user"))
            await session.flush()
            current = await conversation_repository.create_run(
                session, thread_id="phase27-thread", user_id="phase27-user", goal="Compare these papers",
            )
            assert current.input_json["research_graph_generation"] == "legacy"
        async with session_scope() as session:
            await transition_run(session, current.id, RunEvent.CLAIM)

        verification = await verify_generation("candidate", page_size=1)
        assert verification["scanned"] == {"postgres": 2, "neo4j": 2}
        assert (await release("legacy", "candidate"))["active"] == "candidate"
        async with session_scope() as session:
            new_run = await conversation_repository.create_run(
                session, thread_id="phase27-thread", user_id="phase27-user", goal="Compare after publication",
            )
            assert new_run.input_json["research_graph_generation"] == "candidate"

        async with running_server(monkeypatch) as url:
            registry = ToolRegistry()
            await MCPClientManager(url).load(registry)
            for name, args, call in (
                ("postgres_graph_query", GraphQueryArgs(paper_id="p-new", compare_experiments=True), "graph-call"),
                ("search_chunks", ChunkSearchArgs(query="SQuAD F1"), "vector-call"),
            ):
                context = ToolContext(
                    run_id=current.id, user_id="phase27-user", thread_id="phase27-thread",
                    tool_call_id=call, allowed_tools=[name],
                )
                output = await registry.get(name).handler(args, context)
                if name == "postgres_graph_query":
                    lineage = output["graph"]["method_lineage"]
                    assert lineage["generation"] == "legacy"
                    assert lineage["paths"][0]["methods"] == ["method c", "method b", "method a"]
                    comparisons = output["graph"]["experiment_comparison"]["comparisons"]
                    assert comparisons[0]["status"] == "matching_reported_conditions"
                    assert sum(item["type"] == "chunk" for item in output["evidence"]) == 2
                else:
                    assert {row["paper_id"] for row in output["chunks"]} == {"p-new", "p-base"}

        async with session_scope() as session:
            assert await paper_repository.delete(session, "p-base")
            await record_paper_change(session, "p-base")
        await wait_for_projection()
        for generation in ("legacy", "candidate"):
            report = await reconcile("neo4j", "", 10, generation=generation)
            assert report["scanned"] == 1
            assert report["repairs"] == {}
        assert (await release("candidate", "legacy"))["active"] == "legacy"
    finally:
        stop.set()
        await asyncio.wait_for(worker, 10)
        await broker.close()
        await close_db()
